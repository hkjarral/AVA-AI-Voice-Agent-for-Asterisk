"""Opt-in structured transfer recovery (Discussion #931).

A pipeline reply can state a transfer ("I'll put you through to Sales") without the model calling blind_transfer.
When enabled, the engine makes one non-streaming request with the turn's tools that requires blind_transfer, and
executes the result through the normal tool path only if it is exactly one call to the destination both the caller
and the reply named. Anything else fails closed with a short clarification.
"""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.config import AppConfig, OpenAIProviderConfig
from src.core.models import CallSession
from src.engine import Engine
from src.pipelines.base import LLMComponent, LLMResponse, STTComponent
from src.pipelines.openai import OpenAILLMAdapter
from src.tools.base import Tool, ToolCategory, ToolDefinition, ToolParameter
from src.tools.registry import ToolRegistry

from tests.test_pipeline_openai_adapters import (
    _FakeSession,
    _FakeStreamingSession,
    _SSEStream,
    _build_app_config,
)
from tests.test_pipeline_runner_lifecycle import _ResultStreamingStubSTT, _SilentTTS, _StubResolution

TRANSFER = {
    "enabled": True,
    "structured_recovery": {"enabled": True},
    "destinations": {
        "sales": {"type": "extension", "target": "6000", "description": "Sales team"},
        "support": {"type": "extension", "target": "6001", "description": "the support desk"},
    },
}
TOOLS = ["blind_transfer", "hangup_call"]
REPLY = "Sure thing. I'll put you through to the sales team now."
ASK = "Can I talk to sales please"


@pytest.fixture(autouse=True)
def _isolate_cleanup_dedupe(monkeypatch):
    # These isolated engines reuse a synthetic call ID. A prior test's global
    # 15-minute cleanup tombstone must not silently skip this engine's teardown.
    monkeypatch.setattr("src.engine._cleanup_completed_at", {})


def _blind(destination, name="blind_transfer"):
    return {"name": name, "arguments": json.dumps({"destination": destination})}


# ── Eligibility ──


@pytest.mark.parametrize(
    "reply",
    [
        "Sure thing. I'll put you through to the sales team now.",
        "Okay, transferring you to sales.",
        "I\u2019m connecting you to sales now.",
        "Let me put you through to sales.",
        "I will go ahead and transfer you to sales.",
        "Sure thing, I'll transfer you to Sales. Thank you.",
        "Great. I'll transfer you to Sales now.",
    ],
)
def test_present_commitments_are_promises(reply):
    assert Engine._transfer_recovery_destination("Put me through to sales please", reply, TRANSFER, TOOLS) == "sales"


def test_eligible_when_caller_and_reply_name_the_same_single_destination():
    assert Engine._transfer_recovery_destination("Can I talk to sales please", REPLY, TRANSFER, TOOLS) == "sales"
    assert (
        Engine._transfer_recovery_destination(
            "Could you connect me with the support desk?", "Transferring you to the support desk.", TRANSFER, TOOLS
        )
        == "support"
    )


def test_disabled_by_default_and_needs_transfer_and_blind_transfer():
    off = {**TRANSFER, "structured_recovery": {}}
    assert Engine._transfer_recovery_destination(ASK, REPLY, off, TOOLS) is None
    assert Engine._transfer_recovery_destination(ASK, REPLY, {k: v for k, v in TRANSFER.items() if k != "structured_recovery"}, TOOLS) is None
    assert Engine._transfer_recovery_destination(ASK, REPLY, {**TRANSFER, "enabled": False}, TOOLS) is None
    assert Engine._transfer_recovery_destination(ASK, REPLY, TRANSFER, ["hangup_call"]) is None
    assert Engine._transfer_recovery_destination(ASK, REPLY, None, TOOLS) is None


@pytest.mark.parametrize("override", [{"defer_until_playback_complete": False}, {"deferred_strategy": "predial_then_bridge"}])
def test_recovery_requires_the_guarded_deferred_dialplan_path(override):
    assert Engine._transfer_recovery_destination(ASK, REPLY, {**TRANSFER, **override}, TOOLS) is None


@pytest.mark.parametrize(
    "caller",
    [
        "What are your opening hours?",  # caller never asked for sales
        "Sales or support, whichever is free",  # caller named two
        "Can I talk to support",  # caller asked for a different one
        "Please don't transfer me to sales",  # refusal
        "No, not sales",
        "I do not want sales, I'll hold",
        "Sales called me yesterday",  # mentioned, not asked for
    ],
)
def test_caller_must_explicitly_name_that_one_destination(caller):
    assert Engine._transfer_recovery_destination(caller, REPLY, TRANSFER, TOOLS) is None


AFFIRMATIVE = [
    "Can I talk to sales please",
    "Can you transfer me to sales?",
    "Put me through to sales, thanks.",
    "I'd like to speak to the sales team.",
    "Could you connect me with sales",
    "Hi, it's Alex. Get me sales please.",
    "Hi, could you put me through to sales please?",
    "Could you please connect me with the sales team?",
    "Please transfer me to sales now.",
    "Please, transfer me to Sales.",
    "Could you please, connect me with Sales?",
    "I was just wondering if you could transfer me to Sales.",
    "Hi, I was just wondering if you could please transfer me to Sales.",
    "I was wondering whether you could connect me with the sales team?",
    "I was hoping you could put me through to Sales.",
    "Do you think you could connect me to Sales?",
    "I was hoping you could get me Sales.",
]
NOT_A_REQUEST = [
    "Please avoid transferring me to Sales",  # refusal without "not"
    "Please tell me the Sales opening hours",  # information request
    "What time does sales close?",
    "Where is the sales office?",
    "Is sales available today?",
    "I need sales",  # "I need" + destination alone
    "Sales please",  # bare destination: ambiguous, not a request to be put through
    "I want sales",
    "I'd rather talk to sales later, not now",
    "Transfer me. Sales called me yesterday",  # the request and the destination are in different sentences
    "Please transfer me to sales if someone is free",
    "Connect me to sales unless they are busy",
    "Once I finish this question, put me through to sales",
    "Transfer me to sales after you take my details",
    "Transfer me to sales tomorrow",
    "Get me the Sales report, please",
    "Yesterday I asked to speak to Sales",
    "My colleague said connect me with sales",
    "I said 'transfer me to sales' yesterday",
    "Please transfer me to Sales. Scratch that.",
    "Please transfer me to Sales. Forget that.",
    "Connect me to Sales. Actually, keep me here.",
    "I am reading from a script. Please transfer me to Sales.",
    "The example sentence is next. Connect me to Sales.",
    "Will I speak to Sales?",
    "Would I talk to Sales?",
    "Will you speak to Sales?",
    "Could you talk to Sales?",
    "I was wondering if you could transfer me to Sales if someone is free.",  # the condition lands in the destination phrase
    "I was just wondering if you could not transfer me to Sales.",
    "I was wondering if Sales is open.",  # a question, not a request
    "I was wondering if you could transfer me to Sales or Support.",
    "I was wondering if you could transfer me to Sales, maybe.",
    "Do you think you couldn't transfer me to Sales?",
    "I was wondering if you could transfer me to Sales. Only if they're free.",
]


@pytest.mark.parametrize("caller", AFFIRMATIVE)
def test_an_affirmative_request_to_connect_is_eligible(caller):
    assert Engine._transfer_recovery_destination(caller, REPLY, TRANSFER, TOOLS) == "sales"


@pytest.mark.parametrize("caller", NOT_A_REQUEST)
def test_refusals_questions_and_bare_mentions_are_not_eligible(caller):
    assert Engine._transfer_recovery_destination(caller, REPLY, TRANSFER, TOOLS) is None


@pytest.mark.parametrize(
    "reply",
    [
        "Would you like me to put you through to sales?",
        "I can't transfer you to sales right now.",
        "Unfortunately I'm unable to connect you to sales.",
        "If you like, I can put you through to sales.",
        "Once they're free I'll connect you to sales.",
        "Sales is open until five.",
        "I'll put you through to sales or support.",
        "I'll put you through now.",
        "I tried to transfer you to sales earlier.",
        "I'm sorry, I tried to transfer you to sales.",
        "I already put you through to sales before.",
        "The line dropped when I was connecting you to sales.",
        "Sales said to transfer you back to me.",
        "I'll transfer you to Sales if a representative is free.",
        "I'll connect you to Sales unless the queue is full.",
        "I'll transfer you to a supervisor while Sales reviews your account.",
        "I'll connect you to reception for the Sales report.",
        "I'll transfer you to salesforce. Sales can assist later.",
        "I'll transfer you to Sales. Actually, I'll keep you on this line.",
        "I'll transfer you to Sales. Let me check first.",
        "If a representative is free. I'll transfer you to Sales.",
        "Yesterday I said I'll transfer you to Sales.",
        "I said 'I'll transfer you to Sales'.",
    ],
)
def test_reply_must_state_a_transfer_to_exactly_one_destination(reply):
    assert Engine._transfer_recovery_destination(ASK, reply, TRANSFER, TOOLS) is None


def test_destination_match_is_whole_words():
    assert Engine._named_transfer_destinations("the salesforce login", TRANSFER) == []
    assert Engine._named_transfer_destinations("SALES-team", TRANSFER) == ["sales"]


def test_destination_words_are_not_treated_as_conditions_or_refusals():
    cfg = {**TRANSFER, "destinations": {"after-hours": {"description": "After Hours"}}}
    assert Engine._transfer_recovery_destination(
        "Please connect me to After Hours", "I'll transfer you to After Hours.", cfg, TOOLS
    ) == "after-hours"
    assert Engine._transfer_recovery_destination(
        "Please connect me to After Hours after my meeting", "I'll transfer you to After Hours.", cfg, TOOLS
    ) is None
    assert Engine._transfer_recovery_destination(
        "Please connect me to After Hours", "I'll transfer you to After Hours after my meeting.", cfg, TOOLS
    ) is None


def test_polite_followups_do_not_retract_a_direct_request_or_promise():
    assert Engine._transfer_recovery_destination(
        "Transfer me to Sales. Thank you.", "I'll transfer you to Sales. Thank you for waiting.", TRANSFER, TOOLS
    ) == "sales"


# ── Aliases, split names, retrying an unkept promise ──

PEOPLE = {
    **TRANSFER,
    "destinations": {
        **TRANSFER["destinations"],
        "jordan": {"type": "extension", "target": "6002", "description": "Jordan", "aliases": ["Jordy", "the boss"]},
    },
}


def test_aliases_name_a_destination():
    assert Engine._named_transfer_destinations("is the boss in", PEOPLE) == ["jordan"]
    assert Engine._transfer_recovery_destination(
        "Can I talk to Jordy please", "I'll put you through to Jordan now.", PEOPLE, TOOLS
    ) == "jordan"
    assert Engine._validated_transfer_recovery_call([_blind("the boss")], "jordan", PEOPLE)["parameters"] == {
        "destination": "jordan"
    }
    single = {**TRANSFER, "destinations": {"jordan": {"description": "Jordan", "aliases": "Jordy"}}}
    assert Engine._named_transfer_destinations("jordy", single) == ["jordan"]


def test_a_one_word_name_split_by_speech_recognition_still_matches():
    assert Engine._named_transfer_destinations("put me through to jor dan", PEOPLE) == ["jordan"]
    assert Engine._transfer_recovery_destination(
        "Can I talk to Jor Dan please", "I'll put you through to Jordan now.", PEOPLE, TOOLS
    ) == "jordan"
    # Joining never invents a multi-word name or crosses into a longer word.
    assert Engine._named_transfer_destinations("the salesforce login", TRANSFER) == []
    assert Engine._exact_transfer_destinations("sales team", TRANSFER) == ["sales"]
    assert Engine._exact_transfer_destinations("sal es team", TRANSFER) == []
    # A leading article before a split name ("the jor dan") still matches the one-word name.
    assert Engine._exact_transfer_destinations("the jor dan", PEOPLE) == ["jordan"]
    assert Engine._validated_transfer_recovery_call([_blind("the Jor Dan")], "jordan", PEOPLE)["parameters"] == {
        "destination": "jordan"
    }
    # A one-word name that itself starts with "the" keeps matching in its raw split form.
    theatre = {**TRANSFER, "destinations": {"theatre": {"description": "Theatre"}}}
    assert Engine._exact_transfer_destinations("the atre", theatre) == ["theatre"]


@pytest.mark.parametrize(
    "reply",
    ["Let me try again to connect you to sales.", "I'll try to put you through to sales now."],
)
def test_a_renewed_attempt_is_a_promise(reply):
    assert Engine._transfer_recovery_destination(ASK, reply, TRANSFER, TOOLS) == "sales"


PREVIOUS = "Sure. I'll put you through to sales now."


@pytest.mark.parametrize(
    "caller",
    [
        "You still haven't put me through.",
        "It didn't transfer.",
        "Hello. You haven't connected me yet.",
        "Sorry, you didn't put me through to sales.",
        "You haven't transferred me. Please.",
    ],
)
def test_a_complaint_after_the_same_promise_counts_as_the_request(caller):
    reply = "Okay. I'll put you through to sales now."
    assert Engine._transfer_recovery_destination(caller, reply, TRANSFER, TOOLS, PREVIOUS, [ASK]) == "sales"


@pytest.mark.parametrize(
    "caller, previous",
    [
        ("You still haven't put me through.", ""),  # no earlier promise
        ("You still haven't put me through.", "I'll put you through to support now."),  # a different one
        ("You still haven't put me through.", "Would you like me to put you through to sales?"),  # an offer
        ("You didn't put me through to support.", PREVIOUS),  # names another destination
        ("You haven't put me through. Actually, don't bother.", PREVIOUS),  # withdrawn
        ("You haven't put me through. Is support open?", PREVIOUS),
        ("Why haven't you put me through?", PREVIOUS),
        ("You haven't put me through?", PREVIOUS),  # a question, not a complaint
        ("You still haven't transferred me to sales?", PREVIOUS),
        ("Haven't you put me through yet?", PREVIOUS),
        ("I never asked to be transferred", PREVIOUS),
    ],
)
def test_a_complaint_needs_the_same_earlier_promise_and_nothing_else(caller, previous):
    reply = "I'll put you through to sales now."
    assert Engine._transfer_recovery_destination(caller, reply, TRANSFER, TOOLS, previous, [ASK]) is None


BILLING = {
    **TRANSFER,
    "destinations": {**TRANSFER["destinations"], "billing": {"type": "extension", "target": "6003", "description": "Billing"}},
}


@pytest.mark.parametrize(
    "earlier",
    [
        [],  # the caller never named a destination
        ["Can I talk to billing please"],  # asked for billing, the model promised sales
        ["Sales please", "Actually, billing"],  # the latest destination the caller named is billing
        ["Is that sales or billing?"],  # named two
    ],
)
def test_a_complaint_needs_an_earlier_caller_turn_naming_only_that_destination(earlier):
    complaint = "You still haven't put me through."
    reply = "I'll put you through to sales now."
    assert Engine._transfer_recovery_destination(complaint, reply, BILLING, TOOLS, PREVIOUS, earlier) is None
    # Asking for sales and then complaining still works.
    asked = ["Can I talk to billing please", "No, sales please"]
    assert Engine._transfer_recovery_destination(complaint, reply, BILLING, TOOLS, PREVIOUS, asked) == "sales"


def test_split_name_join_is_capped_at_three_words():
    long_name = {**TRANSFER, "destinations": {"reception": {"description": "Reception"}}}
    assert Engine._exact_transfer_destinations("re cep tion", long_name) == ["reception"]
    assert Engine._exact_transfer_destinations("r e cep tion", long_name) == []
    assert Engine._named_transfer_destinations("r e cep tion", long_name) == []


# ── Validation of the recovery result ──


def test_accepts_exactly_one_valid_call_to_the_same_destination():
    call = Engine._validated_transfer_recovery_call([_blind("sales")], "sales", TRANSFER)
    assert call["name"] == "blind_transfer"
    assert call["parameters"] == {"destination": "sales"}
    assert call["id"].startswith("transfer-recovery-")
    # A description naming the same key is the same destination; the key is what executes.
    assert Engine._validated_transfer_recovery_call([_blind("Sales team")], "sales", TRANSFER)["parameters"] == {
        "destination": "sales"
    }


@pytest.mark.parametrize(
    "raw",
    [
        None,
        [],
        [_blind("sales"), _blind("sales")],
        [_blind("support")],
        [_blind("sales", name="hangup_call")],
        [{"name": "blind_transfer", "arguments": "not json"}],
        [{"name": "blind_transfer", "arguments": json.dumps({"destination": 6000})}],
        [{"name": "blind_transfer", "arguments": json.dumps({"target": "sales"})}],
        [_blind("sales and support")],
        [_blind("not sales")],
        [_blind("sales please")],
        [_blind("salesforce")],
    ],
)
def test_rejects_anything_else(raw):
    assert Engine._validated_transfer_recovery_call(raw, "sales", TRANSFER) is None


@pytest.mark.parametrize("other_key", ["regional-desk", "the-regional-desk"])
def test_recovery_destination_alias_must_be_unique_across_the_inventory(other_key):
    cfg = {**TRANSFER, "destinations": {
        "sales": {"description": "Regional Desk"},
        other_key: {"description": "Other team"},
    }}
    assert Engine._validated_transfer_recovery_call([_blind(other_key)], "sales", cfg) is None
    if other_key == "regional-desk":
        assert Engine._validated_transfer_recovery_call([_blind("Regional Desk")], "sales", cfg) is None
    assert Engine._validated_transfer_recovery_call([_blind("sales")], "sales", cfg)["parameters"] == {
        "destination": "sales"
    }


# ── The recovery step: finish status, fail closed, stale results ──


class _Store:
    def __init__(self, session):
        self.session = session

    async def get_by_call_id(self, call_id):
        return self.session


class _Recovering:
    def __init__(self, result=None, delay=0.0, error=None):
        self.result, self.delay, self.error = result, delay, error
        self.requests = []

    async def recover_tool_call(self, call_id, transcript, context, options, tool_name):
        self.requests.append((transcript, tool_name))
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        return self.result


def _engine(session, transfer=TRANSFER):
    engine = Engine.__new__(Engine)
    engine.session_store = _Store(session)
    engine._tool_config_for_session = lambda s: {"tools": {"transfer": transfer}}
    return engine


def _session(**fields):
    session = CallSession(call_id="c1", caller_channel_id="c1")
    for key, value in fields.items():
        setattr(session, key, value)
    return session


async def _recover(engine, session, llm, *, finish="stop", newer=False, reply=REPLY):
    return await engine._pipeline_transfer_recovery(
        call_id="c1",
        session=session,
        pipeline=SimpleNamespace(llm_adapter=llm),
        transcript_text=ASK,
        context_for_llm={"prior_messages": []},
        llm_options={"tools": TOOLS},
        response_text=reply,
        finish_reason=finish,
        newer_input=lambda: newer,
    )


@pytest.mark.asyncio
async def test_recovered_call_goes_to_the_normal_tool_path():
    session = _session()
    llm = _Recovering([_blind("sales")])
    result = await _recover(_engine(session), session, llm)
    assert result["tool_call"]["parameters"] == {"destination": "sales"}
    assert llm.requests == [(ASK, "blind_transfer")]


@pytest.mark.asyncio
async def test_a_complaint_uses_the_last_assistant_reply_from_the_turn_context():
    session = _session()
    llm = _Recovering([_blind("sales")])
    complaint = "You still haven't put me through."
    prior = [
        {"role": "user", "content": ASK},
        {"role": "assistant", "content": PREVIOUS},
        {"role": "user", "content": complaint},
    ]
    result = await _engine(session)._pipeline_transfer_recovery(
        call_id="c1",
        session=session,
        pipeline=SimpleNamespace(llm_adapter=llm),
        transcript_text=complaint,
        context_for_llm={"prior_messages": prior},
        llm_options={"tools": TOOLS},
        response_text=REPLY,
        finish_reason="stop",
        newer_input=lambda: False,
    )
    assert result["tool_call"]["parameters"] == {"destination": "sales"}
    # Without that earlier promise the complaint authorises nothing.
    llm.requests.clear()
    result = await _engine(session)._pipeline_transfer_recovery(
        call_id="c1",
        session=session,
        pipeline=SimpleNamespace(llm_adapter=llm),
        transcript_text=complaint,
        context_for_llm={"prior_messages": prior[:1]},
        llm_options={"tools": TOOLS},
        response_text=REPLY,
        finish_reason="stop",
        newer_input=lambda: False,
    )
    assert result is None and llm.requests == []


@pytest.mark.asyncio
@pytest.mark.parametrize("finish", ["length", "content_filter", "tool_calls", None])
async def test_only_a_completed_reply_is_eligible(finish):
    session = _session()
    llm = _Recovering([_blind("sales")])
    assert await _recover(_engine(session), session, llm, finish=finish) is None
    assert llm.requests == []


@pytest.mark.asyncio
async def test_adapters_without_recovery_are_left_alone():
    session = _session()
    assert await _recover(_engine(session), session, SimpleNamespace()) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "llm",
    [_Recovering(None), _Recovering([_blind("support")]), _Recovering(error=RuntimeError("boom"))],
)
async def test_failure_is_closed_with_one_clarification_and_no_retry(llm):
    session = _session()
    result = await _recover(_engine(session), session, llm)
    assert result == {"clarify": Engine.TRANSFER_RECOVERY_CLARIFICATION}
    assert len(llm.requests) == 1


@pytest.mark.asyncio
async def test_timeout_fails_closed():
    session = _session()
    transfer = {**TRANSFER, "structured_recovery": {"enabled": True, "timeout_sec": 0.5}}
    result = await _recover(_engine(session, transfer), session, _Recovering([_blind("sales")], delay=2))
    assert "clarify" in result


@pytest.mark.asyncio
async def test_excessively_nested_recovery_arguments_fail_closed_with_clarification():
    session = _session()
    raw = [{"name": "blind_transfer", "arguments": "[" * 2000 + "0" + "]" * 2000}]
    result = await _recover(_engine(session), session, _Recovering(raw))
    assert result == {"clarify": Engine.TRANSFER_RECOVERY_CLARIFICATION}


@pytest.mark.asyncio
async def test_clarification_is_configurable():
    session = _session()
    transfer = {**TRANSFER, "structured_recovery": {"enabled": True, "clarification": "Who did you want?"}}
    assert await _recover(_engine(session, transfer), session, _Recovering(None)) == {"clarify": "Who did you want?"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "latest",
    [
        {"cleanup_in_progress": True},
        {"caller_stasis_ended": True},
        {"pending_deferred_transfer": {"id": "t1"}},
        {"current_action": {"type": "transfer"}},
        {"completion_action": {"type": "hangup"}},
        {"conversation_id": "someone-else"},
    ],
)
async def test_stale_results_are_discarded_silently(latest):
    session = _session()
    engine = _engine(session)
    engine.session_store = _Store(_session(**{"conversation_id": session.conversation_id, **latest}))
    assert await _recover(engine, session, _Recovering([_blind("sales")])) == {"stale": True}
    assert await _recover(engine, session, _Recovering(None)) == {"stale": True}  # no clarification either


@pytest.mark.asyncio
async def test_newer_caller_input_or_hangup_discards_the_result():
    session = _session()
    assert await _recover(_engine(session), session, _Recovering([_blind("sales")]), newer=True) == {"stale": True}
    engine = _engine(session)
    engine.session_store = _Store(None)
    assert await _recover(engine, session, _Recovering([_blind("sales")])) == {"stale": True}


# ── OpenAI-compatible adapter ──


def _adapter(session):
    app_config = _build_app_config()
    return OpenAILLMAdapter(
        "openai_llm",
        app_config,
        OpenAIProviderConfig(**app_config.providers["openai"]),
        {"use_realtime": False},
        session_factory=lambda: session,
    )


def _blind_transfer_registry():
    registry = ToolRegistry.isolated()
    registry.register_instance(_BlindTransfer())
    registry.register_instance(_Other())
    return registry


@pytest.mark.asyncio
async def test_generate_reports_finish_reason():
    body = json.dumps({"choices": [{"message": {"content": "hi"}, "finish_reason": "length"}], "usage": {"total_tokens": 3}})
    adapter = _adapter(_FakeSession(body.encode()))
    await adapter.start()
    response = await adapter.generate("c1", "hello", {"system_prompt": "x"}, {})
    assert response.metadata == {"total_tokens": 3, "finish_reason": "length"}


@pytest.mark.asyncio
async def test_generate_stream_records_finish_reason():
    events = [{"choices": [{"delta": {"content": "hi"}}]}, {"choices": [{"delta": {}, "finish_reason": "stop"}]}]
    adapter = _adapter(_FakeStreamingSession(_SSEStream(events)))
    await adapter.start()
    _ = [chunk async for chunk in adapter.generate_stream("c1", "hello", {"system_prompt": "x"}, {})]
    assert adapter._finish_reason_by_call["c1"] == "stop"


@pytest.mark.asyncio
async def test_recovery_request_keeps_the_turns_tools_and_forces_blind_transfer():
    body = {"choices": [{"message": {"tool_calls": [{"id": "x", "type": "function", "function": _blind("sales")}]}}]}
    session = _FakeSession(json.dumps(body).encode())
    adapter = _adapter(session)
    adapter.bind_tool_registry(_blind_transfer_registry())
    await adapter.start()
    turn_tools = ["hangup_call", "blind_transfer"]
    calls = await adapter.recover_tool_call(
        "c1", "sales please", {"system_prompt": "x"}, {"tools": turn_tools}, "blind_transfer"
    )
    assert calls == [_blind("sales")]
    payload = session.requests[0]["json"]
    # The same tools, order and schemas as a normal turn, so a self-hosted server can reuse its prompt cache.
    assert payload["tools"] == adapter._in_call_tool_schemas(adapter._compose_options({"tools": turn_tools}))
    assert [t["function"]["name"] for t in payload["tools"]] == turn_tools
    assert payload["tool_choice"] == {"type": "function", "function": {"name": "blind_transfer"}}
    assert "stream" not in payload


@pytest.mark.asyncio
async def test_recovery_request_needs_the_target_among_the_turns_tools():
    session = _FakeSession(b"{}")
    adapter = _adapter(session)
    adapter.bind_tool_registry(_blind_transfer_registry())
    await adapter.start()
    assert await adapter.recover_tool_call(
        "c1", "x", {"system_prompt": "x"}, {"tools": ["hangup_call"]}, "blind_transfer"
    ) is None
    assert session.requests == []


@pytest.mark.asyncio
async def test_recovery_request_is_not_retried_without_tools():
    session = _FakeSession(b'{"error": {"message": "Failed to call a function"}}', status=400)
    adapter = _adapter(session)
    adapter.bind_tool_registry(_blind_transfer_registry())
    await adapter.start()
    assert await adapter.recover_tool_call("c1", "sales", {"system_prompt": "x"}, {"tools": TOOLS}, "blind_transfer") is None
    assert len(session.requests) == 1


class _BlindTransfer(Tool):
    def __init__(self):
        self.calls = []

    @property
    def definition(self):
        return ToolDefinition(
            name="blind_transfer",
            description="Transfer",
            category=ToolCategory.TELEPHONY,
            parameters=[ToolParameter(name="destination", type="string", description="key", required=True)],
        )

    async def execute(self, parameters, context):
        self.calls.append(dict(parameters))
        return {"status": "success", "message": "Transferring"}


class _Other(Tool):
    @property
    def definition(self):
        return ToolDefinition(name="hangup_call", description="Hang up", category=ToolCategory.TELEPHONY)

    async def execute(self, parameters, context):
        return {"status": "success"}


# ── Through the pipeline turn ──


SHORT_REPLY = "Connecting you to sales."  # the engine waits ~80 ms a character before executing tools


class _PromiseOnlyLLM(LLMComponent):
    """States the transfer without calling the tool; the recovery request then calls it."""

    def __init__(self, recovered):
        self.recovered = recovered
        self.reply = SHORT_REPLY
        self.generated = 0
        self.recovery_requests = []
        self.done = asyncio.Event()

    async def generate(self, call_id, transcript, context, options):
        self.generated += 1
        return LLMResponse(text=self.reply, tool_calls=[], metadata={"finish_reason": "stop"})

    async def recover_tool_call(self, call_id, transcript, context, options, tool_name):
        self.recovery_requests.append((transcript, tool_name))
        self.done.set()
        return self.recovered


async def _run_turn(monkeypatch, llm, caller_text, *, verified=True, stt_adapter=None, stt_options=None):
    engine = Engine(
        AppConfig(
            default_provider="local",
            providers={"local": {"enabled": True}},
            asterisk={"host": "127.0.0.1", "port": 8088, "username": "u", "password": "p", "app_name": "a"},
            llm={"initial_greeting": "", "prompt": "You are helpful", "model": "gpt-4o"},
            pipelines={"p": {}},
            active_pipeline="p",
            audio_transport="audiosocket",
        )
    )
    engine.pipeline_orchestrator._started = True
    stt = stt_adapter or _ResultStreamingStubSTT()
    resolution = _StubResolution(
        stt_adapter=stt, stt_options=stt_options or {"streaming": True, "chunk_ms": 80}, llm_adapter=llm, tts_adapter=_SilentTTS()
    )
    monkeypatch.setattr(engine.pipeline_orchestrator, "get_pipeline", lambda *a, **k: resolution)
    monkeypatch.setattr(
        engine.transport_orchestrator,
        "get_context_config",
        lambda *a, **k: SimpleNamespace(
            prompt=None, greeting=None, tools=TOOLS, in_call_http_tools={}, disable_global_in_call_tools=[]
        ),
    )
    engine.ari_client.set_channel_var = AsyncMock(return_value=True)
    session = CallSession(call_id="call-recovery", caller_channel_id="call-recovery")
    session.pipeline_name = "p"
    session.context_name = "ctx"
    session.allowed_tools = TOOLS
    session.tool_runtime_config = {"tools": {"transfer": TRANSFER}}
    tool = _BlindTransfer()
    registry = ToolRegistry.isolated()
    registry.register_instance(tool)
    registry.register_instance(_Other())
    session.tool_runtime_registry = registry
    await engine.session_store.upsert_call(session)
    await engine._ensure_pipeline_runner(session, forced=True)
    await asyncio.wait_for(stt.started.wait(), timeout=2)
    if caller_text is None:
        pass
    elif verified:
        # Most turn tests start from an explicitly verified queued transcript;
        # separate integration tests cover real source-audio tagging and
        # unsupported plain streaming STT results.
        engine._queue_pipeline_transcript(session, caller_text, session.pipeline_speech_generation)
    else:
        await stt.results.put(caller_text)
    _run_turn.stt = stt
    return engine, session, tool


def _audible_recovery_tts(monkeypatch, engine):
    async def synth(call_id, text, options):
        yield b"\x7f" * 160
    engine.pipeline_orchestrator.get_pipeline().tts_adapter = SimpleNamespace(synthesize=synth)
    monkeypatch.setattr(engine.playback_manager, "play_audio", AsyncMock(return_value="heard"))
    monkeypatch.setattr(engine.playback_manager, "wait_for_playback_end", AsyncMock(return_value=True))


@pytest.mark.asyncio
async def test_turn_executes_the_recovered_transfer_once_without_replaying_the_reply(monkeypatch):
    llm = _PromiseOnlyLLM([_blind("sales")])
    engine, session, tool = await _run_turn(monkeypatch, llm, "Can I talk to sales please")
    _audible_recovery_tts(monkeypatch, engine)
    await asyncio.wait_for(llm.done.wait(), timeout=2)
    for _ in range(250):
        if tool.calls:
            break
        await asyncio.sleep(0.02)
    assert tool.calls == [{"destination": "sales"}]
    assert llm.recovery_requests == [("Can I talk to sales please", "blind_transfer")]
    users = [m for m in session.conversation_history if m["role"] == "user"]
    replies = [m["content"] for m in session.conversation_history if m["role"] == "assistant"]
    assert len(users) == 1 and replies == [SHORT_REPLY]
    await engine._cleanup_call("call-recovery")


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", ["Can you transfer me to sales?", "I'd like to speak to the sales team."])
async def test_turn_recovers_an_affirmative_request(monkeypatch, caller):
    llm = _PromiseOnlyLLM([_blind("sales")])
    engine, session, tool = await _run_turn(monkeypatch, llm, caller)
    _audible_recovery_tts(monkeypatch, engine)
    await asyncio.wait_for(llm.done.wait(), timeout=2)
    for _ in range(250):
        if tool.calls:
            break
        await asyncio.sleep(0.02)
    assert tool.calls == [{"destination": "sales"}]
    await engine._cleanup_call("call-recovery")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "caller",
    [
        "Please avoid transferring me to Sales",
        "Please tell me the Sales opening hours",
        "I need sales",
        "Sales please",
        "Please transfer me to sales if someone is free",
        "Get me the Sales report, please",
        "Yesterday I asked to speak to Sales",
        "Please transfer me to Sales. Scratch that.",
        "I am reading from a script. Please transfer me to Sales.",
    ],
)
async def test_turn_never_transfers_without_an_affirmative_request(monkeypatch, caller):
    """A mistaken promise plus a valid recovery answer still mustn't transfer when the caller didn't ask."""
    llm = _PromiseOnlyLLM([_blind("sales")])
    engine, session, tool = await _run_turn(monkeypatch, llm, caller)
    for _ in range(150):
        if any(m["role"] == "assistant" for m in session.conversation_history):
            break
        await asyncio.sleep(0.02)
    await asyncio.sleep(2.5)  # past the ~80 ms a character the engine waits before tools would run
    assert [m["content"] for m in session.conversation_history if m["role"] == "assistant"] == [SHORT_REPLY]
    assert llm.recovery_requests == [] and tool.calls == []
    await engine._cleanup_call("call-recovery")


@pytest.mark.asyncio
async def test_turn_fails_closed_with_the_clarification_instead_of_the_promise(monkeypatch):
    llm = _PromiseOnlyLLM([])
    engine, session, tool = await _run_turn(monkeypatch, llm, "Can I talk to sales please")
    async def synth(call_id, text, options):
        yield b"\x7f" * 160
    engine.pipeline_orchestrator.get_pipeline().tts_adapter = SimpleNamespace(synthesize=synth)
    monkeypatch.setattr(engine.playback_manager, "play_audio", AsyncMock(return_value="clarification"))
    monkeypatch.setattr(engine.playback_manager, "wait_for_playback_end", AsyncMock(return_value=True))
    await asyncio.wait_for(llm.done.wait(), timeout=2)
    for _ in range(100):
        if any(m["role"] == "assistant" for m in session.conversation_history):
            break
        await asyncio.sleep(0.02)
    replies = [m["content"] for m in session.conversation_history if m["role"] == "assistant"]
    assert replies == [Engine.TRANSFER_RECOVERY_CLARIFICATION]
    assert tool.calls == [] and len(llm.recovery_requests) == 1
    await engine._cleanup_call("call-recovery")


class _StreamingPromiseOnlyLLM(_PromiseOnlyLLM):
    supports_streaming = True

    def __init__(self, recovered):
        super().__init__(recovered)
        self._finish_reason_by_call = {}
        self._pending_tool_calls_by_call = {}

    async def generate_stream(self, call_id, transcript, context, options):
        self._pending_tool_calls_by_call[call_id] = []
        self._finish_reason_by_call[call_id] = "stop"
        yield self.reply


@pytest.mark.asyncio
async def test_streamed_turn_executes_the_recovered_transfer_without_replaying_the_reply(monkeypatch):
    llm = _StreamingPromiseOnlyLLM([_blind("sales")])
    engine, session, tool = await _run_turn(monkeypatch, llm, "Can I talk to sales please")
    await asyncio.wait_for(llm.done.wait(), timeout=2)
    for _ in range(250):
        if tool.calls:
            break
        await asyncio.sleep(0.02)
    assert tool.calls == [{"destination": "sales"}]
    assert llm.generated == 0 and len(llm.recovery_requests) == 1
    replies = [m["content"] for m in session.conversation_history if m["role"] == "assistant"]
    assert [m["role"] for m in session.conversation_history].count("user") == 1 and replies == [SHORT_REPLY]
    await engine._cleanup_call("call-recovery")


@pytest.mark.asyncio
async def test_streamed_turn_fails_closed_after_the_spoken_promise(monkeypatch):
    llm = _StreamingPromiseOnlyLLM(None)
    engine, session, tool = await _run_turn(monkeypatch, llm, "Can I talk to sales please")
    async def synth(call_id, text, options):
        if text == Engine.TRANSFER_RECOVERY_CLARIFICATION:
            yield b"\x7f" * 160
    engine.pipeline_orchestrator.get_pipeline().tts_adapter = SimpleNamespace(synthesize=synth)
    monkeypatch.setattr(engine.playback_manager, "play_audio", AsyncMock(return_value="clarification"))
    monkeypatch.setattr(engine.playback_manager, "wait_for_playback_end", AsyncMock(return_value=True))
    await asyncio.wait_for(llm.done.wait(), timeout=2)
    for _ in range(100):
        if len([m for m in session.conversation_history if m["role"] == "assistant"]) == 2:
            break
        await asyncio.sleep(0.02)
    replies = [m["content"] for m in session.conversation_history if m["role"] == "assistant"]
    assert replies == [SHORT_REPLY, Engine.TRANSFER_RECOVERY_CLARIFICATION]
    assert tool.calls == [] and llm.generated == 0
    await engine._cleanup_call("call-recovery")


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("reply", [
    "I'll transfer you to Sales if a representative is free.",
    "I'll transfer you to a supervisor while Sales reviews your account.",
])
async def test_conditional_or_incidental_promises_never_request_or_dispatch_recovery(monkeypatch, streaming, reply):
    llm = (_StreamingPromiseOnlyLLM if streaming else _PromiseOnlyLLM)([_blind("sales")])
    llm.reply = reply
    engine, session, tool = await _run_turn(monkeypatch, llm, ASK)
    try:
        for _ in range(100):
            if any(m["role"] == "assistant" for m in session.conversation_history):
                break
            await asyncio.sleep(0.02)
        assert [m["content"] for m in session.conversation_history if m["role"] == "assistant"] == [reply]
        assert llm.recovery_requests == [] and tool.calls == []
    finally:
        await engine._cleanup_call(session.call_id)


def test_malformed_tool_call_entry_voids_the_recovery_answer():
    body = {
        "choices": [
            {"message": {"tool_calls": [{"id": "x", "type": "function", "function": _blind("sales")}, None]}}
        ]
    }
    adapter = _adapter(_FakeSession(json.dumps(body).encode()))
    adapter.bind_tool_registry(_blind_transfer_registry())

    async def run():
        await adapter.start()
        return await adapter.recover_tool_call("c1", "sales", {"system_prompt": "x"}, {"tools": TOOLS}, "blind_transfer")

    assert asyncio.run(run()) is None


class _CallerSpeaksDuringRecovery(_PromiseOnlyLLM):
    """The caller speaks again while the recovery request is out; the dialog loop dequeues it meanwhile."""

    async def generate(self, call_id, transcript, context, options):
        self.generated += 1
        text = SHORT_REPLY if self.generated == 1 else "Okay."
        return LLMResponse(text=text, tool_calls=[], metadata={"finish_reason": "stop"})

    async def recover_tool_call(self, call_id, transcript, context, options, tool_name):
        self.recovery_requests.append((transcript, tool_name))
        await _run_turn.stt.results.put("Actually don't transfer me")
        await asyncio.sleep(0.5)
        self.done.set()
        return self.recovered


@pytest.mark.asyncio
async def test_caller_speaking_during_recovery_drops_the_transfer_and_the_unspoken_promise(monkeypatch):
    llm = _CallerSpeaksDuringRecovery([_blind("sales")])
    # Force the aggregation flush so the turn runs beside the dialog loop,
    # which can dequeue the correction while recovery is still out.
    engine, session, tool = await _run_turn(monkeypatch, llm, "Get me sales")
    engine.pipeline_orchestrator.get_pipeline().llm_options.update(
        aggregation_min_words=99, aggregation_min_chars=999
    )
    await asyncio.wait_for(llm.done.wait(), timeout=5)
    assert engine._pipeline_transcript_queues[session.call_id].empty()
    await asyncio.sleep(2.5)
    assert tool.calls == []
    assert SHORT_REPLY not in [m["content"] for m in session.conversation_history if m["role"] == "assistant"]
    await engine._cleanup_call("call-recovery")


@pytest.mark.asyncio
async def test_caller_speaking_during_the_playback_wait_drops_the_recovered_transfer(monkeypatch):
    llm = _PromiseOnlyLLM([_blind("sales")])
    engine, session, tool = await _run_turn(monkeypatch, llm, "Can I talk to sales please")
    await asyncio.wait_for(llm.done.wait(), timeout=2)
    # The engine waits ~80 ms a character so the promise is heard before the tool runs; speak inside that window.
    await asyncio.sleep(0.3)
    await _run_turn.stt.results.put("Wait, don't")
    await asyncio.sleep(2.5)
    assert tool.calls == []
    await engine._cleanup_call("call-recovery")


class _HeldRecoveryLLM(_StreamingPromiseOnlyLLM):
    def __init__(self, recovered, streaming):
        super().__init__(recovered)
        self.supports_streaming = streaming
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def recover_tool_call(self, call_id, transcript, context, options, tool_name):
        self.recovery_requests.append((transcript, tool_name))
        self.entered.set()
        await self.release.wait()
        self.done.set()
        return self.recovered


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("interrupt_at", ["recovery", "playback_wait"])
async def test_accepted_barge_in_invalidates_recovery_before_stt_and_stop_finish(
    monkeypatch, streaming, interrupt_at
):
    llm = _HeldRecoveryLLM([_blind("sales")], streaming)
    engine, session, tool = await _run_turn(monkeypatch, llm, ASK)
    stopping = asyncio.Event()
    release_stop = asyncio.Event()
    interrupted = None

    async def slow_stop(*args, **kwargs):
        stopping.set()
        await release_stop.wait()
        return True

    try:
        await asyncio.wait_for(llm.entered.wait(), timeout=2)
        if interrupt_at == "playback_wait":
            llm.release.set()
            await asyncio.wait_for(llm.done.wait(), timeout=2)
            await asyncio.sleep(0.05)
        monkeypatch.setattr(engine.streaming_playback_manager, "stop_streaming_playback", slow_stop)
        session.media_rx_confirmed = True
        before = session.barge_in_count
        interrupted = asyncio.create_task(engine._apply_barge_in_action(
            session.call_id, source="talkdetect", reason="ChannelTalkingStarted"
        ))
        await asyncio.wait_for(stopping.wait(), timeout=2)
        # Neither STT nor the slow playback stop has finished, but the caller's
        # accepted interruption must already invalidate this recovery turn.
        assert session.barge_in_count == before + 1
        llm.release.set()
        await asyncio.wait_for(llm.done.wait(), timeout=2)
        await asyncio.sleep(len(SHORT_REPLY) * 0.08 + 0.2)
        assert tool.calls == []
        replies = [m["content"] for m in session.conversation_history if m["role"] == "assistant"]
        assert Engine.TRANSFER_RECOVERY_CLARIFICATION not in replies
        if not streaming and interrupt_at == "recovery":
            assert SHORT_REPLY not in replies
    finally:
        release_stop.set()
        if interrupted:
            await interrupted
        await engine._cleanup_call(session.call_id)


@pytest.mark.asyncio
async def test_streamed_clarification_waits_for_the_promise_audio(monkeypatch):
    llm = _StreamingPromiseOnlyLLM(None)
    polls = []
    spoken_after = []
    engine, session, tool = await _run_turn(monkeypatch, llm, "Can I talk to sales please")

    def still_playing(call_id, stream_id=None):
        polls.append(stream_id)
        return len(polls) <= 3

    async def speak(call_id, pipeline, message, action, *, owner_check=None, on_playback_started=None):
        spoken_after.append(len(polls))
        if on_playback_started:
            await on_playback_started()
        return True

    monkeypatch.setattr(engine.streaming_playback_manager, "is_stream_active", still_playing)
    monkeypatch.setattr(engine, "_speak_pipeline_transfer_announcement", speak)
    await asyncio.wait_for(llm.done.wait(), timeout=2)
    for _ in range(100):
        if spoken_after:
            break
        await asyncio.sleep(0.02)
    assert spoken_after == [4]  # spoken only once the stream reported it had finished
    await engine._cleanup_call("call-recovery")


async def _clarify_with_playback_stuck(monkeypatch, stop_works, stop_confirmed=True):
    """Playback still active when the wait's deadline passes: returns (calls to stop, speech, active when spoken)."""
    llm = _StreamingPromiseOnlyLLM(None)
    state = {"playing": True, "stops": 0}
    spoken = []
    engine, session, tool = await _run_turn(monkeypatch, llm, "Can I talk to sales please")

    def is_active(call_id, stream_id=None):
        return state["playing"]

    async def stop(call_id, **kwargs):
        state["stops"] += 1
        if stop_works:
            state["playing"] = False
        return stop_confirmed

    async def speak(call_id, pipeline, message, action, *, owner_check=None, on_playback_started=None):
        spoken.append(state["playing"])
        if on_playback_started:
            await on_playback_started()
        return True

    monkeypatch.setattr(engine.streaming_playback_manager, "is_stream_active", is_active)
    monkeypatch.setattr(engine.streaming_playback_manager, "stop_streaming_playback", stop)
    monkeypatch.setattr(engine, "_speak_pipeline_transfer_announcement", speak)
    monkeypatch.setattr(engine, "TRANSFER_RECOVERY_STOP_WAIT_SEC", 0.2)
    await asyncio.wait_for(llm.done.wait(), timeout=2)
    for _ in range(300):  # the deadline is ~80 ms a character of the promise plus 3 s
        if spoken or state["stops"]:
            break
        await asyncio.sleep(0.05)
    await asyncio.sleep(0.5)  # past the stop wait: anything still to be said has been said
    recovery_stops = state["stops"]
    await engine._cleanup_call("call-recovery")
    return recovery_stops, spoken, tool.calls


@pytest.mark.asyncio
async def test_promise_still_playing_at_the_deadline_is_stopped_before_clarifying(monkeypatch):
    stops, spoken, calls = await _clarify_with_playback_stuck(monkeypatch, stop_works=True)
    assert stops == 1 and spoken == [False] and calls == []  # stopped, confirmed ended, then clarified


@pytest.mark.asyncio
async def test_promise_that_will_not_stop_skips_the_clarification(monkeypatch):
    stops, spoken, calls = await _clarify_with_playback_stuck(monkeypatch, stop_works=False)
    assert stops == 1 and spoken == [] and calls == []  # never talks over the promise


@pytest.mark.asyncio
async def test_unconfirmed_remote_stop_skips_clarification_even_if_local_stream_is_gone(monkeypatch):
    stops, spoken, calls = await _clarify_with_playback_stuck(
        monkeypatch, stop_works=True, stop_confirmed=False
    )
    assert stops == 1 and spoken == [] and calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("outcome", ["empty", "start_failed", "started_undrained"])
async def test_clarification_history_requires_playback_start(monkeypatch, outcome, streaming):
    llm = _HeldRecoveryLLM(None, streaming=streaming)
    engine, session, tool = await _run_turn(monkeypatch, llm, ASK)
    synthesized = asyncio.Event()

    async def synth(call_id, text, options):
        if text == Engine.TRANSFER_RECOVERY_CLARIFICATION:
            if outcome != "empty":
                yield b"\x7f" * 160
            synthesized.set()

    start = AsyncMock(return_value="clarification" if outcome == "started_undrained" else None)
    monkeypatch.setattr(engine.playback_manager, "play_audio", start)
    monkeypatch.setattr(engine.playback_manager, "wait_for_playback_end", AsyncMock(return_value=False))
    try:
        await asyncio.wait_for(llm.entered.wait(), timeout=2)
        engine.pipeline_orchestrator.get_pipeline().tts_adapter = SimpleNamespace(synthesize=synth)
        llm.release.set()
        await asyncio.wait_for(synthesized.wait(), timeout=2)
        await asyncio.sleep(0.05)
        replies = [m["content"] for m in session.conversation_history if m["role"] == "assistant"]
        assert (Engine.TRANSFER_RECOVERY_CLARIFICATION in replies) == (outcome == "started_undrained")
        assert [m["role"] for m in session.conversation_history].count("user") == 1
        if outcome == "empty":
            start.assert_not_awaited()
        else:
            assert start.await_args.kwargs["owner_check"]()
        assert tool.calls == []
    finally:
        await engine._cleanup_call(session.call_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
async def test_caller_correction_during_clarification_synthesis_suppresses_playback_and_history(monkeypatch, streaming):
    llm = _HeldRecoveryLLM(None, streaming=streaming)
    engine, session, tool = await _run_turn(monkeypatch, llm, ASK)
    synthesizing = asyncio.Event()
    release_tts = asyncio.Event()
    synthesized = asyncio.Event()

    async def synth(call_id, text, options):
        if text == Engine.TRANSFER_RECOVERY_CLARIFICATION:
            synthesizing.set()
            await release_tts.wait()
            yield b"\x7f" * 160
            synthesized.set()

    start = AsyncMock(return_value="obsolete-clarification")
    monkeypatch.setattr(engine.playback_manager, "play_audio", start)
    try:
        await asyncio.wait_for(llm.entered.wait(), timeout=2)
        engine.pipeline_orchestrator.get_pipeline().tts_adapter = SimpleNamespace(synthesize=synth)
        llm.release.set()
        await asyncio.wait_for(synthesizing.wait(), timeout=2)
        await _run_turn.stt.results.put("Don't transfer me")
        for _ in range(100):
            if not engine._pipeline_transcript_queues[session.call_id].empty():
                break
            await asyncio.sleep(0.01)
        assert not engine._pipeline_transcript_queues[session.call_id].empty()
        release_tts.set()
        await asyncio.wait_for(synthesized.wait(), timeout=2)
        await asyncio.sleep(0.05)
        start.assert_not_awaited()
        assert not any(m.get("content") == Engine.TRANSFER_RECOVERY_CLARIFICATION for m in session.conversation_history)
        assert tool.calls == []
    finally:
        release_tts.set()
        await engine._cleanup_call(session.call_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
async def test_cleanup_cancels_a_dequeued_flush_recovery_before_adapter_release(monkeypatch, streaming):
    class Held(_HeldRecoveryLLM):
        def __init__(self):
            super().__init__([_blind("sales")], streaming=streaming)
            self.cancelled = asyncio.Event()

        async def recover_tool_call(self, *args):
            try:
                return await super().recover_tool_call(*args)
            except asyncio.CancelledError:
                self.cancelled.set()
                raise

    llm = Held()
    engine, session, tool = await _run_turn(monkeypatch, llm, "Get me sales")
    released = asyncio.Event()

    async def release(call_id):
        assert llm.cancelled.is_set(), "recovery must end before releasing its adapter"
        released.set()

    monkeypatch.setattr(engine.pipeline_orchestrator, "release_pipeline", release)
    engine.pipeline_orchestrator.get_pipeline().llm_options.update(
        aggregation_min_words=99, aggregation_min_chars=999
    )
    try:
        await asyncio.wait_for(llm.entered.wait(), timeout=5)
        await engine._cleanup_call(session.call_id)
        assert llm.cancelled.is_set()
        assert released.is_set()
        assert not llm.release.is_set()
        assert tool.calls == []
    finally:
        llm.release.set()
        await engine._cleanup_call(session.call_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("source,speech", [
    ("talkdetect", True), ("transport", True), ("audiosocket", True),
    ("transport", False), ("audiosocket", False),
])
async def test_listening_speech_invalidates_recovery_before_stt_but_silence_does_not(
    monkeypatch, streaming, source, speech
):
    llm = _HeldRecoveryLLM([_blind("sales")], streaming)
    engine, session, tool = await _run_turn(monkeypatch, llm, ASK)
    if not streaming:
        _audible_recovery_tts(monkeypatch, engine)
    try:
        await asyncio.wait_for(llm.entered.wait(), timeout=2)
        session.audio_capture_enabled = True
        session.tts_playing = False
        session.tts_ended_ts = 0
        before = session.pipeline_speech_generation
        pcm = (b"\xd0\x07" if speech else b"\x00\x00") * 160
        if source == "talkdetect":
            await engine._handle_channel_talking_started({"channel": {"id": session.call_id}})
        elif source == "transport":
            await engine._on_transport_pcm(session.call_id, pcm, 8000, source="test-transport")
        else:
            from src.audio.audiosocket_protocol import AudioSocketAudioFrame
            engine.conn_to_channel["recovery-conn"] = session.call_id
            session.audiosocket_conn_id = "recovery-conn"
            await engine._audiosocket_handle_audio(
                "recovery-conn", AudioSocketAudioFrame(pcm, 0x10, "slin", 8000)
            )
        assert (session.pipeline_speech_generation > before) == speech
        assert engine._pipeline_transcript_queues[session.call_id].empty()
        assert session.barge_in_count == 0
        llm.release.set()
        await asyncio.wait_for(llm.done.wait(), timeout=2)
        await asyncio.sleep(len(SHORT_REPLY) * 0.08 + 0.2)
        assert tool.calls == ([] if speech else [{"destination": "sales"}])
    finally:
        llm.release.set()
        await engine._cleanup_call(session.call_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["empty", "start_failed", "started_undrained", "confirmed"])
async def test_recovered_serial_promise_records_only_started_playback(monkeypatch, outcome):
    llm = _HeldRecoveryLLM([_blind("sales")], streaming=False)
    engine, session, tool = await _run_turn(monkeypatch, llm, ASK)
    synthesized = asyncio.Event()

    async def synth(call_id, text, options):
        if outcome != "empty":
            yield b"\x7f" * 160
        synthesized.set()

    start = AsyncMock(return_value="promise" if outcome in {"started_undrained", "confirmed"} else None)
    monkeypatch.setattr(engine.playback_manager, "play_audio", start)
    monkeypatch.setattr(engine.playback_manager, "wait_for_playback_end", AsyncMock(return_value=outcome == "confirmed"))
    try:
        await asyncio.wait_for(llm.entered.wait(), timeout=2)
        engine.pipeline_orchestrator.get_pipeline().tts_adapter = SimpleNamespace(synthesize=synth)
        llm.release.set()
        await asyncio.wait_for(synthesized.wait(), timeout=2)
        await asyncio.sleep(0.05)
        replies = [m["content"] for m in session.conversation_history if m["role"] == "assistant"]
        assert (SHORT_REPLY in replies) == (outcome in {"started_undrained", "confirmed"})
        assert [m["role"] for m in session.conversation_history].count("user") == 1
        if outcome == "empty":
            start.assert_not_awaited()
        else:
            assert start.await_args.kwargs["owner_check"]()
        await asyncio.sleep(len(SHORT_REPLY) * 0.08 + 0.2)
        assert tool.calls == ([{"destination": "sales"}] if outcome == "confirmed" else [])
    finally:
        await engine._cleanup_call(session.call_id)


@pytest.mark.asyncio
async def test_correction_during_recovered_serial_promise_synthesis_suppresses_speech_and_transfer(monkeypatch):
    class QuietAfterPromise(_HeldRecoveryLLM):
        async def generate(self, *args):
            if self.generated:
                return LLMResponse(text="", tool_calls=[])
            return await super().generate(*args)

    llm = QuietAfterPromise([_blind("sales")], streaming=False)
    engine, session, tool = await _run_turn(monkeypatch, llm, ASK)
    entered = asyncio.Event()
    release = asyncio.Event()
    synthesized = asyncio.Event()

    async def synth(call_id, text, options):
        entered.set()
        await release.wait()
        yield b"\x7f" * 160
        synthesized.set()

    start = AsyncMock(return_value="obsolete-promise")
    monkeypatch.setattr(engine.playback_manager, "play_audio", start)
    try:
        await asyncio.wait_for(llm.entered.wait(), timeout=2)
        engine.pipeline_orchestrator.get_pipeline().tts_adapter = SimpleNamespace(synthesize=synth)
        llm.release.set()
        await asyncio.wait_for(entered.wait(), timeout=2)
        await _run_turn.stt.results.put("Don't transfer me")
        for _ in range(100):
            if not engine._pipeline_transcript_queues[session.call_id].empty():
                break
            await asyncio.sleep(0.01)
        assert not engine._pipeline_transcript_queues[session.call_id].empty()
        release.set()
        await asyncio.wait_for(synthesized.wait(), timeout=2)
        await asyncio.sleep(0.05)
        start.assert_not_awaited()
        assert not any(m.get("content") == SHORT_REPLY for m in session.conversation_history)
        assert tool.calls == []
    finally:
        release.set()
        await engine._cleanup_call(session.call_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("raises", [False, True])
async def test_failed_recovered_transfer_speaks_safe_failure_without_retry(monkeypatch, streaming, raises):
    llm = _HeldRecoveryLLM([_blind("sales")], streaming)
    engine, session, tool = await _run_turn(monkeypatch, llm, ASK)
    _audible_recovery_tts(monkeypatch, engine)

    async def fail(parameters, context):
        tool.calls.append(parameters)
        if raises:
            raise RuntimeError("private routing diagnostic")
        return {"status": "failed", "message": "Invalid transfer type: private routing diagnostic"}

    monkeypatch.setattr(tool, "execute", fail)
    try:
        await asyncio.wait_for(llm.entered.wait(), timeout=2)
        llm.release.set()
        for _ in range(250):
            if any(m.get("content") == Engine.TRANSFER_RECOVERY_FAILED for m in session.conversation_history):
                break
            await asyncio.sleep(0.02)
        replies = [m["content"] for m in session.conversation_history if m["role"] == "assistant"]
        assert replies == [SHORT_REPLY, Engine.TRANSFER_RECOVERY_FAILED]
        assert tool.calls == [{"destination": "sales"}]
        assert len(llm.recovery_requests) == 1
        assert all("private routing diagnostic" not in text for text in replies)
    finally:
        await engine._cleanup_call(session.call_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("newer_speech", [False, True])
async def test_request_queued_behind_tts_retains_its_speech_epoch(monkeypatch, newer_speech):
    class Busy(_PromiseOnlyLLM):
        def __init__(self):
            super().__init__([_blind("sales")])
            self.transcripts = []

        async def generate(self, call_id, transcript, context, options):
            self.transcripts.append(transcript)
            return LLMResponse(
                text="One moment." if len(self.transcripts) == 1 else SHORT_REPLY,
                tool_calls=[], metadata={"finish_reason": "stop"},
            )

    llm = Busy()
    engine, session, tool = await _run_turn(monkeypatch, llm, "Please tell me something")
    entered, release = asyncio.Event(), asyncio.Event()

    async def synth(call_id, text, options):
        if text == "One moment.":
            entered.set()
            await release.wait()
            return
        yield b"\x7f" * 160

    engine.pipeline_orchestrator.get_pipeline().tts_adapter = SimpleNamespace(
        synthesize=synth, downstream_mode_override="file"
    )
    monkeypatch.setattr(engine.playback_manager, "play_audio", AsyncMock(return_value="heard"))
    monkeypatch.setattr(engine.playback_manager, "wait_for_playback_end", AsyncMock(return_value=True))
    try:
        await asyncio.wait_for(entered.wait(), timeout=2)
        engine._queue_pipeline_transcript(session, ASK, session.pipeline_speech_generation)
        for _ in range(100):
            if not engine._pipeline_transcript_queues[session.call_id].empty():
                break
            await asyncio.sleep(0.01)
        assert not engine._pipeline_transcript_queues[session.call_id].empty()
        if newer_speech:
            session.audio_capture_enabled = True
            session.tts_playing = False
            await engine._handle_channel_talking_started({"channel": {"id": session.call_id}})
        release.set()
        await asyncio.wait_for(llm.done.wait(), timeout=2)
        await asyncio.sleep(len(SHORT_REPLY) * 0.08 + 0.2)
        assert llm.transcripts == ["Please tell me something", ASK]
        assert tool.calls == ([] if newer_speech else [{"destination": "sales"}])
    finally:
        release.set()
        await engine._cleanup_call(session.call_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["transport", "audiosocket"])
async def test_recovery_media_observer_ignores_protected_echo_without_dropping_stt_audio(monkeypatch, source):
    import time
    from src.audio.audiosocket_protocol import AudioSocketAudioFrame
    llm = _HeldRecoveryLLM([_blind("sales")], streaming=False)
    engine, session, tool = await _run_turn(monkeypatch, llm, ASK)
    try:
        await asyncio.wait_for(llm.entered.wait(), timeout=2)
        engine.config.barge_in.post_tts_end_protection_ms = 500
        session.audio_capture_enabled = True
        session.tts_playing = False
        pcm = b"\xd0\x07" * 160
        engine.conn_to_channel["recovery-conn"] = session.call_id
        session.audiosocket_conn_id = "recovery-conn"

        async def deliver():
            if source == "transport":
                await engine._on_transport_pcm(session.call_id, pcm, 8000, source="test-transport")
            else:
                await engine._audiosocket_handle_audio(
                    "recovery-conn", AudioSocketAudioFrame(pcm, 0x10, "slin", 8000)
                )

        before = session.pipeline_speech_generation
        session.tts_ended_ts = time.time()
        await deliver()
        assert session.pipeline_speech_generation == before
        assert not engine._pipeline_queues[session.call_id].empty()
        session.tts_ended_ts = time.time() - 1
        await deliver()
        assert session.pipeline_speech_generation > before
    finally:
        llm.release.set()
        await engine._cleanup_call(session.call_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("phase", ["synthesis", "startup"])
async def test_recovery_speech_deadline_releases_the_dialog_without_unstarted_history(monkeypatch, streaming, phase):
    next_turn = asyncio.Event()

    class NextTurn(_HeldRecoveryLLM):
        async def generate(self, *args):
            if self.recovery_requests:
                next_turn.set()
                return LLMResponse(text="", tool_calls=[])
            return await super().generate(*args)

        async def generate_stream(self, *args):
            if self.recovery_requests:
                next_turn.set()
                return
            async for chunk in super().generate_stream(*args):
                yield chunk

    llm = NextTurn(None, streaming=streaming)
    engine, session, tool = await _run_turn(monkeypatch, llm, ASK)
    cancelled = asyncio.Event()

    async def stall():
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    async def synth(call_id, text, options):
        if text == Engine.TRANSFER_RECOVERY_CLARIFICATION:
            if phase == "synthesis":
                await stall()
            yield b"\x7f" * 160

    async def start(*args, **kwargs):
        await stall()

    monkeypatch.setattr(engine, "TRANSFER_RECOVERY_SPEECH_START_TIMEOUT_SEC", 0.05)
    monkeypatch.setattr(engine.playback_manager, "play_audio", start)
    try:
        await asyncio.wait_for(llm.entered.wait(), timeout=2)
        engine.pipeline_orchestrator.get_pipeline().tts_adapter = SimpleNamespace(synthesize=synth)
        llm.release.set()
        await asyncio.wait_for(cancelled.wait(), timeout=2)
        await _run_turn.stt.results.put("What can you help me with?")
        await asyncio.wait_for(next_turn.wait(), timeout=2)
        assert not any(m.get("content") == Engine.TRANSFER_RECOVERY_CLARIFICATION for m in session.conversation_history)
        assert tool.calls == []
    finally:
        await engine._cleanup_call(session.call_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("stop_confirmed,local_ends_after_stop", [(False, False), (False, True), (True, True)])
async def test_recovered_tool_and_failure_speech_wait_for_confirmed_promise_stop(monkeypatch, stop_confirmed, local_ends_after_stop):
    llm = _HeldRecoveryLLM([_blind("sales")], streaming=True)
    engine, session, tool = await _run_turn(monkeypatch, llm, ASK)
    _audible_recovery_tts(monkeypatch, engine)
    active = True
    stopped = asyncio.Event()

    async def stop(*args, **kwargs):
        nonlocal active
        if local_ends_after_stop:
            active = False
        stopped.set()
        return stop_confirmed

    async def fail(parameters, context):
        assert not active
        tool.calls.append(parameters)
        return {"status": "failed", "message": "private diagnostic"}

    monkeypatch.setattr(engine.streaming_playback_manager, "is_stream_active", lambda *args: active)
    monkeypatch.setattr(engine.streaming_playback_manager, "stop_streaming_playback", stop)
    monkeypatch.setattr(tool, "execute", fail)
    try:
        await asyncio.wait_for(llm.entered.wait(), timeout=2)
        llm.release.set()
        await asyncio.sleep(0.2)
        assert tool.calls == []
        await asyncio.wait_for(stopped.wait(), timeout=7)
        await asyncio.sleep(0.1)
        assert tool.calls == ([{"destination": "sales"}] if stop_confirmed else [])
        heard_failure = any(m.get("content") == Engine.TRANSFER_RECOVERY_FAILED for m in session.conversation_history)
        assert heard_failure == stop_confirmed
    finally:
        await engine._cleanup_call(session.call_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
async def test_unverified_streaming_stt_stays_on_ordinary_dialogue(monkeypatch, streaming):
    llm = (_StreamingPromiseOnlyLLM if streaming else _PromiseOnlyLLM)([_blind("sales")])
    engine, session, tool = await _run_turn(monkeypatch, llm, ASK, verified=False)
    try:
        for _ in range(100):
            if any(m.get("content") == SHORT_REPLY for m in session.conversation_history):
                break
            await asyncio.sleep(0.02)
        assert any(m.get("content") == SHORT_REPLY for m in session.conversation_history)
        assert llm.recovery_requests == [] and tool.calls == []
    finally:
        await engine._cleanup_call(session.call_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["legacy", "batched"])
async def test_unverified_chunked_audio_is_dialogue_only(monkeypatch, source):
    class Chunked(STTComponent):
        supports_streaming = False

        def __init__(self):
            self.started = asyncio.Event()

        async def open_call(self, *args, **kwargs):
            self.started.set()

        async def transcribe(self, *args, **kwargs):
            return ASK

    llm = _PromiseOnlyLLM([_blind("sales")])
    engine, session, tool = await _run_turn(
        monkeypatch, llm, None, stt_adapter=Chunked(), stt_options={"streaming": False, "chunk_ms": 80}
    )
    try:
        audio = b"\xd0\x07" * 1280
        session.audio_capture_enabled = True
        if source == "legacy":
            engine._pipeline_queues[session.call_id].put_nowait(audio)
        else:
            await engine._on_transport_pcm(session.call_id, audio, 16000, source="test-transport")
        for _ in range(100):
            if llm.generated:
                break
            await asyncio.sleep(0.02)
        assert llm.generated == 1
        assert llm.recovery_requests == [] and tool.calls == []
    finally:
        await engine._cleanup_call(session.call_id)


@pytest.mark.asyncio
async def test_plain_early_flush_result_cannot_authorize_recovery(monkeypatch):
    stt = _ResultStreamingStubSTT()
    entered, release = asyncio.Event(), asyncio.Event()

    async def flush(*args):
        entered.set()
        await release.wait()
        return ASK

    stt.flush_speech = flush
    llm = _PromiseOnlyLLM([_blind("sales")])
    engine, session, tool = await _run_turn(monkeypatch, llm, None, stt_adapter=stt)
    engine.pipeline_orchestrator.get_pipeline().options_summary = lambda: {"stt": {}}
    try:
        await engine._handle_channel_talking_finished({"channel": {"id": session.call_id}})
        await asyncio.wait_for(entered.wait(), timeout=2)
        session.audio_capture_enabled = True
        session.tts_playing = False
        session.tts_ended_ts = 0
        await engine._handle_channel_talking_started({"channel": {"id": session.call_id}})
        release.set()
        for _ in range(100):
            if llm.generated:
                break
            await asyncio.sleep(0.02)
        assert llm.generated == 1
        assert llm.recovery_requests == [] and tool.calls == []
    finally:
        release.set()
        await engine._cleanup_call(session.call_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("buffered", [False, True])
@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("newer_speech", [False, True])
async def test_chunked_stt_uses_source_audio_epoch_through_backlog(monkeypatch, buffered, streaming, newer_speech):
    class Chunked(STTComponent):
        supports_streaming = False

        def __init__(self):
            self.started, self.entered, self.release = asyncio.Event(), asyncio.Event(), asyncio.Event()
            self.calls = 0

        async def open_call(self, *args, **kwargs):
            self.started.set()

        async def transcribe(self, *args, **kwargs):
            self.calls += 1
            if self.calls == 1:
                self.entered.set()
                await self.release.wait()
                return ""
            return ASK if self.calls == 2 else ""

    stt = Chunked()
    llm = (_StreamingPromiseOnlyLLM if streaming else _PromiseOnlyLLM)([_blind("sales")])
    engine, session, tool = await _run_turn(
        monkeypatch, llm, None, stt_adapter=stt,
        stt_options={"streaming": False, "chunk_ms": 80, "utterance_buffering": buffered,
                     "segment_silence_ms": 40, "segment_energy_threshold": 600},
    )
    session.audio_capture_enabled = True
    _audible_recovery_tts(monkeypatch, engine)

    async def send(audio):
        await engine._on_transport_pcm(session.call_id, audio, 16000, source="test-transport")

    async def utterance():
        for _ in range(6 if buffered else 4):
            await send(b"\xd0\x07" * 320)
        if buffered:
            for _ in range(2):
                await send(bytes(640))

    try:
        await utterance()
        await asyncio.wait_for(stt.entered.wait(), timeout=2)
        await utterance()
        if newer_speech:
            await send(b"\xd0\x07" * 320)  # Stop has not produced an STT final.
        stt.release.set()
        await asyncio.wait_for(llm.done.wait(), timeout=3)
        await asyncio.sleep(len(SHORT_REPLY) * 0.08 + 0.2)
        assert tool.calls == ([] if newer_speech else [{"destination": "sales"}])
    finally:
        stt.release.set()
        await engine._cleanup_call(session.call_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", [{"choices": {"bad": {}}}, {"choices": [{"message": [1]}]}, {"choices": [1]}])
async def test_malformed_recovery_response_shapes_return_none(shape):
    adapter = _adapter(_FakeSession(json.dumps(shape).encode()))
    adapter.bind_tool_registry(_blind_transfer_registry())
    await adapter.start()
    assert await adapter.recover_tool_call("c", ASK, {}, {"tools": TOOLS}, "blind_transfer") is None


@pytest.mark.asyncio
async def test_explicit_custom_recovery_type_is_rejected():
    body = {"choices": [{"message": {"tool_calls": [{"type": "custom", "function": _blind("sales")}]}}]}
    adapter = _adapter(_FakeSession(json.dumps(body).encode()))
    adapter.bind_tool_registry(_blind_transfer_registry())
    await adapter.start()
    assert await adapter.recover_tool_call("c", ASK, {}, {"tools": TOOLS}, "blind_transfer") is None


@pytest.mark.asyncio
async def test_dropped_serial_tool_entry_cannot_authorize_recovery(monkeypatch):
    body = {"choices": [{"finish_reason": "stop", "message": {
        "content": SHORT_REPLY, "tool_calls": [{"function": {"name": "blind_transfer", "arguments": "{"}}]
    }}]}
    adapter = _adapter(_FakeSession(json.dumps(body).encode()))
    adapter.bind_tool_registry(_blind_transfer_registry())
    await adapter.start()
    response = await adapter.generate("c", ASK, {}, {"tools": TOOLS})
    assert response.tool_calls == [] and response.metadata["had_tool_calls"] is True

    class OriginalToolEntry(_PromiseOnlyLLM):
        async def generate(self, *args):
            return response

    llm = OriginalToolEntry([_blind("sales")])
    engine, session, tool = await _run_turn(monkeypatch, llm, ASK)
    try:
        await asyncio.sleep(0.1)
        assert llm.recovery_requests == [] and tool.calls == []
    finally:
        await engine._cleanup_call(session.call_id)


@pytest.mark.asyncio
async def test_timeout_after_a_tool_delta_clears_recovery_finish_reason():
    class TimeoutAfterTool(_SSEStream):
        async def __anext__(self):
            if not self._lines:
                raise asyncio.TimeoutError("after finish")
            return self._lines.pop(0)

    stream = TimeoutAfterTool([{"choices": [{"finish_reason": "stop", "delta": {
        "content": SHORT_REPLY, "tool_calls": [{"index": 0, "function": {"name": "blind_transfer", "arguments": "{"}}]
    }}]}])
    stream._lines.pop()  # no [DONE]; the connection times out after its tool delta
    adapter = _adapter(_FakeStreamingSession(stream))
    adapter.bind_tool_registry(_blind_transfer_registry())
    await adapter.start()
    assert [chunk async for chunk in adapter.generate_stream("c", ASK, {}, {"tools": TOOLS})] == [SHORT_REPLY]
    assert adapter._finish_reason_by_call["c"] is None
    assert adapter._pending_tool_calls_by_call["c"] == []


def test_unicode_qualifiers_remain_part_of_the_exact_destination():
    cfg = {**TRANSFER, "destinations": {"tokyo-desk": {"description": "Sales – 東京"}}}
    assert Engine._transfer_recovery_destination("Connect me to Sales", "I'll transfer you to Sales – 東京.", cfg, TOOLS) is None
    assert Engine._transfer_recovery_destination("Connect me to Sales – 東京", "I'll transfer you to Sales – 東京.", cfg, TOOLS) == "tokyo-desk"
    cfg["destinations"]["tokyo-desk"]["description"] = "東京"
    assert Engine._validated_transfer_recovery_call([_blind("東京")], "tokyo-desk", cfg)


def test_resampled_boundary_keeps_old_utterance_epoch_when_new_speech_closes_silence():
    from src.engine import _PipelineUtteranceBuffer
    segmenter = _PipelineUtteranceBuffer({"segment_silence_ms": 40})
    voice = b"\xd0\x07" * 320
    old_audio = voice[:-2] + voice * 5  # first 8→16 kHz resampler frame can be 638 bytes
    assert segmenter.feed(voice[:-2], 1) == []
    for epoch in range(2, 7):
        assert segmenter.feed(voice, epoch) == []
    assert segmenter.feed(bytes(640), 6) == []
    assert segmenter.feed(bytes(640), 6) == []
    ready = segmenter.feed(voice, 7)
    assert ready == [old_audio + bytes(1280) + voice[:2]]
    assert segmenter.completed_generations == [6]


def _input_fence(session):
    return {key: getattr(session, key) for key in (
        "pipeline_speech_generation", "pipeline_transcript_generation", "barge_in_count"
    )}


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["pipeline_speech_generation", "pipeline_transcript_generation", "barge_in_count"])
async def test_new_input_during_deferred_drain_retires_recovered_action(monkeypatch, key):
    from tests.test_deferred_transfer_commit_audio_gate import _build_engine, _armed_session
    engine = _build_engine()
    session = await _armed_session(engine, "recovered-drain")
    action = session.pending_deferred_transfer
    action["_recovery_fence"] = _input_fence(session)
    commit = AsyncMock(return_value={"status": "success"})

    async def drain(call_id):
        setattr(session, key, getattr(session, key) + 1)
        return True

    monkeypatch.setattr(engine, "_play_deferred_transfer_local_handoff", AsyncMock(return_value=False))
    monkeypatch.setattr(engine, "_wait_for_deferred_transfer_audio_drain", drain)
    monkeypatch.setattr("src.tools.telephony.deferred_transfer.commit_pending_deferred_transfer", commit)
    assert await engine._commit_pending_deferred_transfer_for_call(
        session.call_id, session, expected_action_id=action["id"]
    ) is None
    commit.assert_not_awaited()
    assert session.pending_deferred_transfer is None and not getattr(session, "transfer_active", False)


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["pipeline_speech_generation", "pipeline_transcript_generation", "barge_in_count"])
@pytest.mark.parametrize("phase", ["validation", "claimed"])
async def test_shared_handoff_claim_and_last_owner_check_enforce_recovery_fence(monkeypatch, key, phase):
    from tests.test_deferred_transfer_commit_audio_gate import _build_engine, _armed_session
    from src.tools.context import ToolExecutionContext
    from src.tools.telephony.dialplan_handoff import continue_to_dialplan
    engine = _build_engine()
    session = await _armed_session(engine, "recovered-claim")
    action = session.pending_deferred_transfer
    fence = _input_fence(session)
    action["_recovery_fence"] = fence
    context = ToolExecutionContext(
        call_id=session.call_id, caller_channel_id=session.caller_channel_id,
        session_store=engine.session_store, ari_client=engine.ari_client,
        expected_session=session, recovery_input_fence=fence,
    )

    async def validate(*args, **kwargs):
        if phase == "validation":
            setattr(session, key, getattr(session, key) + 1)
        return True

    async def before_dispatch():
        if phase == "claimed":
            setattr(session, key, getattr(session, key) + 1)

    monkeypatch.setattr(engine.ari_client, "dialplan_target_exists", validate)
    post = AsyncMock(return_value=True)
    monkeypatch.setattr(engine.ari_client, "continue_in_dialplan", post)
    result = await continue_to_dialplan(
        context=context, target="6000", description="Sales", transfer_type="extension",
        dialplan_context="from-internal", transfer_state="transferring",
        expected_deferred_id=action["id"], before_dispatch=before_dispatch,
    )
    assert result.get("ownership_lost")
    post.assert_not_awaited()
    assert not getattr(session, "transfer_active", False) and not session.handoff_action_id


@pytest.mark.asyncio
async def test_recovery_fence_does_not_reverse_an_already_submitted_accepted_handoff(monkeypatch):
    from tests.test_deferred_transfer_commit_audio_gate import _build_engine, _armed_session
    from src.tools.context import ToolExecutionContext
    from src.tools.telephony.dialplan_handoff import continue_to_dialplan
    engine = _build_engine()
    session = await _armed_session(engine, "recovered-submitted")
    action = session.pending_deferred_transfer
    action["_recovery_fence"] = _input_fence(session)
    context = ToolExecutionContext(
        call_id=session.call_id, caller_channel_id=session.caller_channel_id,
        session_store=engine.session_store, ari_client=engine.ari_client,
        expected_session=session, recovery_input_fence=action["_recovery_fence"],
    )

    async def accepted(*args, **kwargs):
        session.pipeline_speech_generation += 1
        return True

    monkeypatch.setattr(engine.ari_client, "dialplan_target_exists", AsyncMock(return_value=True))
    monkeypatch.setattr(engine.ari_client, "continue_in_dialplan", accepted)
    result = await continue_to_dialplan(
        context=context, target="6000", description="Sales", transfer_type="extension",
        dialplan_context="from-internal", transfer_state="transferring", expected_deferred_id=action["id"],
    )
    assert result["status"] == "success" and session.transfer_active
    assert not await engine._cancel_stale_recovery_action(session.call_id, session, action)


@pytest.mark.asyncio
async def test_unfenced_legacy_handoff_retains_existing_behavior(monkeypatch):
    from tests.test_deferred_transfer_commit_audio_gate import _build_engine, _armed_session
    from src.tools.context import ToolExecutionContext
    from src.tools.telephony.dialplan_handoff import continue_to_dialplan
    engine = _build_engine()
    session = await _armed_session(engine, "ordinary-handoff")
    context = ToolExecutionContext(
        call_id=session.call_id, caller_channel_id=session.caller_channel_id,
        session_store=engine.session_store, ari_client=engine.ari_client, expected_session=session,
    )

    async def validate(*args, **kwargs):
        session.pipeline_speech_generation += 1
        return True

    post = AsyncMock(return_value=True)
    monkeypatch.setattr(engine.ari_client, "dialplan_target_exists", validate)
    monkeypatch.setattr(engine.ari_client, "continue_in_dialplan", post)
    result = await continue_to_dialplan(
        context=context, target="6000", description="Sales", transfer_type="extension",
        dialplan_context="from-internal", transfer_state="transferring",
        expected_deferred_id=session.pending_deferred_transfer["id"],
    )
    assert result["status"] == "success"
    post.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
async def test_correction_during_recovered_handoff_announcement_cancels_pending_action(monkeypatch, streaming):
    from src.tools.telephony.deferred_transfer import (
        build_deferred_transfer_action, store_pending_deferred_transfer, build_deferred_transfer_result,
    )
    llm = _HeldRecoveryLLM([_blind("sales")], streaming)
    engine, session, tool = await _run_turn(monkeypatch, llm, ASK)
    entered, release = asyncio.Event(), asyncio.Event()
    handoff_message = "Transferring you to Sales now."

    async def arm(parameters, context):
        tool.calls.append(parameters)
        action = build_deferred_transfer_action(
            source_tool="blind_transfer", commit_tool="blind_transfer", transfer_type="extension",
            target="6000", description="Sales", destination_key="sales",
        )
        status, pending = await store_pending_deferred_transfer(context, action)
        assert status == "armed" and pending["_recovery_fence"] == context.recovery_input_fence
        return build_deferred_transfer_result(action=pending, message=handoff_message)

    async def synth(call_id, text, options):
        if text == handoff_message:
            entered.set()
            await release.wait()
        yield b"\x7f" * 160

    monkeypatch.setattr(tool, "execute", arm)
    monkeypatch.setattr(engine.playback_manager, "play_audio", AsyncMock(return_value="heard"))
    monkeypatch.setattr(engine.playback_manager, "wait_for_playback_end", AsyncMock(return_value=True))
    commit = AsyncMock()
    monkeypatch.setattr(engine, "_commit_pending_deferred_transfer_for_call", commit)
    try:
        await asyncio.wait_for(llm.entered.wait(), timeout=2)
        engine.pipeline_orchestrator.get_pipeline().tts_adapter = SimpleNamespace(synthesize=synth)
        llm.release.set()
        await asyncio.wait_for(entered.wait(), timeout=4)
        session.audio_capture_enabled = True
        session.tts_playing = False
        session.tts_ended_ts = 0
        await engine._handle_channel_talking_started({"channel": {"id": session.call_id}})
        release.set()
        for _ in range(100):
            if session.pending_deferred_transfer is None:
                break
            await asyncio.sleep(0.01)
        assert session.pending_deferred_transfer is None
        commit.assert_not_awaited()
        assert not any(m.get("content") == handoff_message for m in session.conversation_history)
    finally:
        release.set()
        await engine._cleanup_call(session.call_id)
