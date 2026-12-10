"""Opt-in message recovery: a reply says the caller's message is saved, but the model never called the tool.

One forced request for the configured message tool runs in the background (it never holds up the turn); the
tool is then executed directly (so its own checks decide what is saved). Only a caller who asked to leave a
message can trigger it, once per call, and a failed recovery queues a turn so the agent tells the caller.
"""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.config import AppConfig
from src.core.models import CallSession
from src.core.no_input_watchdog import NoInputPolicy
from src.engine import Engine
from src.pipelines.base import LLMComponent, LLMResponse
from src.tools.base import Tool, ToolCategory, ToolDefinition, ToolParameter
from src.tools.execution_history import record_in_call_tool_result
from src.tools.registry import ToolRegistry

from tests.test_pipeline_runner_lifecycle import _ResultStreamingStubSTT, _SilentTTS, _StubResolution
from tests.test_pipeline_transfer_recovery import _Recovering, _session, _Store

TOOL = "take_message"
CFG = {"message_recovery": {"enabled": True, "tool": TOOL}}
REPLY = "Thanks, Alex. I've noted that and I'll let Jordan know."
ASK = "Can I leave a message for Jordan? Could they call me back about Saturday?"
ARGS = {"caller_name": "Alex Taylor", "for_person": "Jordan", "message": "Call me back about Saturday."}


def _call(name=TOOL, args=ARGS):
    return {"name": name, "arguments": json.dumps(args) if isinstance(args, dict) else args}


class _SavingTool:
    def __init__(self, delay=0.0):
        self.calls, self.delay = [], delay

    async def execute(self, parameters, context):
        if self.delay:
            await asyncio.sleep(self.delay)
        self.calls.append(dict(parameters))
        return {"status": "success", "message": '{"ok": true}'}


def _engine(session, tools_cfg=CFG, tool=None):
    engine = Engine.__new__(Engine)
    engine.session_store = _Store(session)
    engine._tool_config_for_session = lambda s: {"tools": tools_cfg}
    engine.ari_client = None
    engine.tool = tool or _SavingTool()
    registry = SimpleNamespace(get=lambda name: engine.tool if name == TOOL else None, canonicalize_tool_name=str)
    engine._tool_registry_for_session = lambda s: registry
    engine._message_recovery_calls = set()
    engine._message_recovery_failed_args = {}
    engine.notes = []
    engine._queue_pipeline_transcript = lambda s, text, generation: engine.notes.append(text)
    return engine


async def _recover(engine, session, llm, *, reply=REPLY, finish="stop", tools=(TOOL,), caller=ASK, prior=()):
    """Starts the recovery; returns the tool's result once the background task ends (or None if not started)."""
    task = engine._pipeline_message_recovery(
        call_id="c1",
        session=session,
        pipeline=SimpleNamespace(llm_adapter=llm),
        transcript_text=caller,
        context_for_llm={"prior_messages": list(prior)},
        llm_options={"tools": list(tools), "max_tokens": 200},
        response_text=reply,
        finish_reason=finish,
    )
    return None if task is None else await task


@pytest.mark.parametrize(
    "reply",
    [
        REPLY,
        "Message saved, Alex.",
        "Got it. I'll pass that on to Jordan.",
        "I've got your message, Alex. Jordan will be told you called.",
        "Of course. I'll make sure Jordan knows to call you back.",
        "I'll save your message for Jordan.",
        "I'll note that down.",
        "I'll note down your message.",
    ],
)
def test_claims(reply):
    assert Engine._message_claim(reply)


@pytest.mark.parametrize(
    "reply",
    [
        "Sure, I can take a message for Jordan. What's your name?",
        "What would you like me to pass on to Jordan?",
        "Would you like me to let Jordan know?",
        "Sorry, I couldn't save that message.",
        "Jordan isn't available right now.",
        "I'll save a seat for you on Saturday.",  # a booking promise, not the message
        "I'll note down your number.",  # a detail, not the message
    ],
)
def test_not_claims(reply):
    assert not Engine._message_claim(reply)


@pytest.mark.asyncio
async def test_a_claim_without_the_tool_recovers_one_call():
    session = _session()
    llm = _Recovering([_call()])
    engine = _engine(session)
    result = await _recover(engine, session, llm)
    assert result["status"] == "success" and engine.tool.calls == [ARGS]
    assert llm.requests == [(ASK, TOOL)] and engine.notes == []


@pytest.mark.asyncio
@pytest.mark.parametrize("reply, saved", [("I'll note down your message.", True), ("I'll save a seat for you.", False)])
async def test_a_note_down_claim_recovers_and_a_booking_promise_does_not(reply, saved):
    session = _session()
    llm = _Recovering([_call()])
    engine = _engine(session)
    await _recover(engine, session, llm, reply=reply)
    assert (llm.requests, engine.tool.calls) == (([(ASK, TOOL)], [ARGS]) if saved else ([], []))


@pytest.mark.asyncio
async def test_recovery_does_not_block_the_turn_and_caps_tokens():
    session = _session()
    seen = {}

    class _Slow(_Recovering):
        async def recover_tool_call(self, call_id, transcript, context, options, tool_name):
            seen["max_tokens"] = options.get("max_tokens")
            return await super().recover_tool_call(call_id, transcript, context, options, tool_name)

    engine = _engine(session)
    task = engine._pipeline_message_recovery(
        call_id="c1", session=session, pipeline=SimpleNamespace(llm_adapter=_Slow([_call()], delay=0.3)),
        transcript_text=ASK, context_for_llm={}, llm_options={"tools": [TOOL]}, response_text=REPLY,
        finish_reason="stop",
    )
    assert isinstance(task, asyncio.Task) and not task.done()  # returned at once, before the LLM answered
    await task
    assert seen["max_tokens"] == 160 and engine.tool.calls == [ARGS]


@pytest.mark.asyncio
async def test_the_cap_also_overrides_a_pipeline_max_completion_tokens():
    session = _session()
    seen = {}

    class _Seeing(_Recovering):
        async def recover_tool_call(self, call_id, transcript, context, options, tool_name):
            seen.update(options)
            return await super().recover_tool_call(call_id, transcript, context, options, tool_name)

    engine = _engine(session)
    await engine._pipeline_message_recovery(
        call_id="c1", session=session, pipeline=SimpleNamespace(llm_adapter=_Seeing([_call()])),
        transcript_text=ASK, context_for_llm={}, llm_options={"tools": [TOOL], "max_completion_tokens": 4096},
        response_text=REPLY, finish_reason="stop",
    )
    assert seen["max_tokens"] == seen["max_completion_tokens"] == 160


@pytest.mark.asyncio
async def test_a_message_saved_while_recovery_ran_is_not_saved_twice():
    session = _session()
    llm = _Recovering([_call()], delay=0.1)
    engine = _engine(session)
    task = engine._pipeline_message_recovery(
        call_id="c1", session=session, pipeline=SimpleNamespace(llm_adapter=llm), transcript_text=ASK,
        context_for_llm={}, llm_options={"tools": [TOOL]}, response_text=REPLY, finish_reason="stop",
    )
    session.tool_calls = [{"name": TOOL, "status": "success"}]  # the model called it itself on the next turn
    assert await task is None and engine.tool.calls == []


@pytest.mark.asyncio
async def test_nothing_when_disabled_not_allowed_not_a_claim_or_not_finished():
    session = _session()
    llm = _Recovering([_call()])
    assert await _recover(_engine(session, {}), session, llm) is None
    assert await _recover(_engine(session, {"message_recovery": {"enabled": False, "tool": TOOL}}), session, llm) is None
    assert await _recover(_engine(session), session, llm, tools=("blind_transfer",)) is None
    assert await _recover(_engine(session), session, llm, reply="What's your name, please?") is None
    assert await _recover(_engine(session), session, llm, finish="length") is None
    # There is no default tool: without one configured, nothing happens.
    assert await _recover(_engine(session, {"message_recovery": {"enabled": True}}), session, llm) is None
    assert llm.requests == []


@pytest.mark.asyncio
async def test_nothing_once_the_tool_already_succeeded_on_this_call():
    session = _session(tool_calls=[{"name": TOOL, "status": "success"}])
    llm = _Recovering([_call()])
    assert await _recover(_engine(session), session, llm) is None
    assert llm.requests == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "record",
    [
        {"name": TOOL, "status": "error"},
        # The MCP call itself succeeded, but the server refused the message in its own content.
        {"name": TOOL, "status": "success", "message": '{"ok": false, "error": "the caller hasn\'t said that name"}'},
    ],
)
async def test_a_failed_or_refused_earlier_try_still_allows_recovery(record):
    session = _session(tool_calls=[record])
    assert (await _recover(_engine(session), session, _Recovering([_call()])))["status"] == "success"


@pytest.mark.parametrize(
    "message, succeeded",
    [('{"ok": true, "saved": true}', True), ("Message saved.", True), (None, True), ('{"ok": false}', False)],
)
def test_tool_record_success_reads_the_tools_own_ok(message, succeeded):
    assert Engine._tool_record_succeeded({"status": "success", "message": message}) is succeeded


@pytest.mark.asyncio
async def test_the_message_is_still_saved_after_the_caller_hangs_up():
    session = _session()
    gone = _engine(session)
    gone.session_store = _Store(None)
    assert (await _recover(gone, session, _Recovering([_call()])))["status"] == "success"
    assert gone.tool.calls == [ARGS]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw",
    [
        None,
        [],
        [_call(), _call()],
        [_call(name="blind_transfer")],
        [_call(args="not json")],
        [_call(args=json.dumps(["a list"]))],
        [None],
    ],
)
async def test_anything_but_one_well_formed_call_to_the_tool_is_not_saved_and_the_caller_is_told(raw):
    session = _session()
    engine = _engine(session)
    assert await _recover(engine, session, _Recovering(raw)) is None
    assert engine.notes == [Engine.MESSAGE_RECOVERY_FAILED_NOTE] and engine.tool.calls == []


@pytest.mark.asyncio
async def test_timeout_saves_nothing_and_the_caller_is_told():
    session = _session()
    engine = _engine(session, {"message_recovery": {"enabled": True, "tool": TOOL, "timeout_sec": 0.5}})
    assert await _recover(engine, session, _Recovering([_call()], delay=2)) is None
    assert engine.notes == [Engine.MESSAGE_RECOVERY_FAILED_NOTE]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "caller, reply",
    [
        ("Book me in for Saturday at ten.", "I'll let you know once that is booked."),
        ("It's 12 Example Street.", "Thanks. I have noted your address."),
        ("Could Jordan call me back about Saturday?", REPLY),  # asks for a callback, not to leave a message
        ("No, I don't want to leave a message.", REPLY),
        ("Can you let me know when Jordan is back?", REPLY),
    ],
)
async def test_the_assistant_claim_alone_never_saves_a_message(caller, reply):
    session = _session()
    llm = _Recovering([_call()])
    engine = _engine(session)
    assert await _recover(engine, session, llm, caller=caller, reply=reply) is None
    assert llm.requests == [] and engine.tool.calls == [] and engine.notes == []


# Every request, refusal, withdrawal and message-body case raised in review. Each runs through the detector and
# through the actual recovery with a save claim, so a later change cannot quietly reopen an earlier one.
CALLER_REQUEST_CASES = [
    (["Can I leave a message?"], 0),
    (["Hi", "Please take a message for Sam", "It's about Friday"], 1),
    (["Tell Sam that the parcel arrived."], 0),
    (["Let Sam know I called."], 0),
    (["Please let me know when it's booked."], None),
    (["Tell me the opening hours."], None),
    (["I don't need to leave a message."], None),
    # A later withdrawal or refusal cancels an earlier request; a new request after it counts.
    (["Can I leave a message for Sam?", "Actually, never mind."], None),
    (["Can I leave a message? Forget it."], None),
    (["Can I leave a message?", "No, I don't want to leave a message after all."], None),
    (["Can I leave a message?", "Never mind.", "Sorry, can I leave a message after all?"], 2),
    (["Can I leave a message?", "It's about Friday. Don't forget it's urgent."], 0),
    (["Can I leave a message?", "Please don't forget it."], 0),
    (["Can I leave a message?", "Do not forget the message."], 0),
    (["Can I leave a message?", "Actually, forget it."], None),
    # A negation inside the message body is neither a refusal nor a withdrawal.
    (["Can I leave a message for Sam?", "Tell him I can't make it Friday."], 0),
    (["Can I leave a message for Sam? Tell him I can't make it Friday."], 0),
    (["Can I leave a message for Sam?", "Tell him not to forget that the meeting moved to Monday."], 0),
    (["Can I leave a message for Sam?", "Tell him never to forget it."], 0),
    (["Never mind, just take a message for Sam."], 0),
    (["Please tell Sam that I never received his email."], 0),
    (["Please take a message for Sam: the parcel never arrived."], 0),
    (["Hi", "Please tell Sam that I never received his email."], 1),
    (["Never mind.", "Please tell Sam that I never received his email."], 1),
    (["No, don't take a message."], None),
    (["I don't want to leave a message."], None),
    (["Please tell Sam that I never received his email.", "No, don't take a message."], None),
    # A negation governs the request when only a joining word, a pronoun and an auxiliary separate them.
    (["I wanted to leave a message but not anymore."], None),
    (["I was going to leave a message but I don't want to anymore."], None),
    (["I wanted to leave a message but that is not necessary now."], None),
    (["I wanted to leave a message for Sam but I no longer need to."], None),
    (["I wanted to leave a message and now I don't need to."], None),
    (["Please take a message but actually don't."], None),
    (["I wanted to leave a message but I'm saying not to."], None),
    (["Please take a message but never mind."], None),
    (["Please take a message but don't."], None),
    (["Please take a message, actually no."], None),
    (["Can I leave a message?", "Actually, no."], None),
    (["Can I leave a message?", "Forget it."], None),
    # The same withdrawals with a comma before the joining word.
    (["I wanted to leave a message, but not anymore."], None),
    (["I wanted to leave a message, and now I don't need to."], None),
    (["Please take a message, but actually don't."], None),
    # A bare negation that repeats the request refuses it.
    (["Please take a message but actually do not take a message."], None),
    (["Please take a message but don't leave a message."], None),
    (["Please take a message, but actually don't want to leave a message."], None),
    # A later positive request still counts after a refusal.
    (["No, don't take a message. Actually, please take a message for Sam."], 0),
    (["Don't take a message.", "Actually yes, please take a message for Sam."], 1),
    # Otherwise a negation after the request is message body, however the body is introduced.
    (["Please take a message for Sam explaining I can't make it."], 0),
    (["Please take a message for Sam to say I'm not coming."], 0),
    (["Tell Sam I'll be late but don't wait for me."], 0),
    (["Please take a message for Sam but the office no longer needs the delivery."], 0),
    (["Please take a message for Sam that I can't make it."], 0),
    (["Take a message for Sam but don't call his mobile."], 0),  # a bare "don't" governs only at the end
    (["Please take a message for Sam, but the office no longer needs the delivery."], 0),
    (["I can't stay long, but can I leave a message?"], 0),  # a negation before a joining word is not a refusal
    (["Can I leave a message?", "Actually, no one answered his phone."], 0),
    # "No thanks" on its own does not cancel the request (documented).
    (["Can I leave a message? No thanks."], 0),
    # A refusal governs every verb coordinated with it; a joining word that starts a new clause ends it.
    (["I don't want to call and leave a message."], None),
    (["I don't want to call and then leave a message."], None),
    (["I want to call and leave a message."], 0),
    (["I didn't get through to Sam, and I'd like to leave a message."], 0),
    # "Never mind X" with its own object, or after a content lead-in, is dictated message content.
    (["Can I leave a message?", "Tell Sam I can't make Friday. Never mind the parking pass."], 0),
    (["Can I leave a message? Never mind the parking pass."], 0),
    (["Please take a message for Sam. The message is: never mind the invoice."], 0),
    (["Please take a message for Sam. The message is: never mind."], 0),
    (["Please take a message for Sam. The message is: forget it."], 0),
    (["Take a message for Sam: never mind the invoice."], 0),
    (["Can I leave a message for Sam?", "The message is: never mind the invoice."], 0),
    # A self-correction after the lead-in is the caller talking again, so it still withdraws.
    (["Take a message for Sam: actually, never mind."], None),
    (["Take a message for Sam: no wait, never mind."], None),
    (["Take a message for Sam: actually, forget it."], None),
    # A standalone "never mind", or one about the message, still withdraws it.
    (["Can I leave a message?", "Never mind."], None),
    (["Can I leave a message?", "Never mind then."], None),
    (["Can I leave a message?", "Never mind, thanks."], None),
    (["Can I leave a message?", "Never mind about it."], None),
    (["Can I leave a message?", "Never mind the message."], None),
    (["Can I leave a message?", "Forget the message."], None),
    # A later refusal in the same sentence still refuses, elliptical or after body text.
    (["Please take a message, I don't want to leave one."], None),
    (["Please take a message, actually I don't need to."], None),
    (["Tell Sam I can't make it but I don't want to leave a message."], None),
    (["Tell Sam I can't make it, but I don't want to leave a message."], None),
    (["Can I leave a message for Sam?", "He doesn't need to call back."], 0),
    # A refusal inside dictated content is content; a standalone one, or one after a self-correction, refuses.
    (["Please take a message for Sam.", "The message is: do not leave a message on my mobile."], 0),
    (["Please take a message for Sam: do not leave a message on my mobile."], 0),
    (["Please take a message for Sam.", "Do not leave a message."], None),
    (["Please take a message for Sam: actually, don't leave a message."], None),
    # A colon alone is not a content lead-in: it needs a request before it or "the message is".
    (["Quick question: can I leave a message for Sam?"], 0),
    # Reported speech is not a request to this agent.
    (["Sam asked me to leave a message on his office voicemail."], None),

    (["Sam asked me to leave a message.", "Can I leave a message for Sam?"], 1),
    (["Sam asked me to leave a message, so I'm calling."], None),
    # A direct request in the same sentence as reported speech still counts.
    (["Sam asked me to call, so please take a message for him."], 0),
    (["Sam asked me to call so please take a message for him."], 0),
    (["Sam asked me to call, but please take a message for him."], 0),
    # A lead-in makes only the rest of its own sentence dictated: a later sentence still withdraws or refuses.
    (["Please take a message for Sam. The message is: call me back. Never mind."], None),
    (["Please take a message for Sam: call me back. Forget the message."], None),
    (["Please take a message for Sam: call me back. I don't want to leave a message."], None),
    # A standing request in an earlier sentence or turn makes a colon a lead-in.
    (["Can I leave a message for Sam?", "Yes: I don't want to leave a message on his mobile, call my landline."], 0),
    (["Please take a message for Sam. Quick note: never mind."], 0),
    # A refused, reported or withdrawn request is not standing, so a later colon doesn't hide a new request.
    (["I don't want to leave a message.", "Quick question: can I leave a message for Sam?"], 1),
    (["Sam asked me to leave a message.", "Quick question: can I leave a message for Sam?"], 1),
    (["Can I leave a message for Sam?", "Actually, never mind.", "One more thing: can I leave a message for Bob?"], 2),
    (["I don't want to leave a message. Quick question: can I leave a message for Sam?"], 0),
    # An apology inside dictated content is content; a correction word that opens a clause still withdraws.
    (["Please take a message for Sam. The message is: I am sorry, do not leave a message on my mobile."], 0),
    (["Please take a message for Sam.", "The message is: I am sorry, do not leave a message on my mobile."], 0),
    (["Please take a message for Sam: I am sorry, do not leave a message on my mobile."], 0),
    (["Please take a message for Sam: I am sorry, actually, never mind."], None),
    (["Please take a message for Sam. The message is: I am sorry. Never mind."], None),
    (["Please take a message for Sam. The message is: I am sorry, call me back.", "Actually, never mind."], None),
    # A repeated identical sentence keeps its own offset, so the first copy is not read as dictated.
    (["Quick question: can I leave a message? Quick question: can I leave a message?"], 0),
    (["Quick question: can I leave a message?", "Quick question: can I leave a message?"], 0),
    (["Quick question: can I leave a message? Quick question: can I leave a message? Never mind."], None),
    (["Please take a message for Sam. The message is: sorry I missed you, do not leave a message on my mobile."], 0),
    (["Quick question: can I leave a message; Quick question: can I leave a message?"], 0),
    # A correction word straight before the refusal corrects without a comma too; a dictated apology is content.
    (["Please take a message for Sam: actually don't leave a message."], None),
    (["Please take a message for Sam: actually do not leave a message."], None),
    (["Please take a message for Sam. The message is: sorry I missed you, don't leave a message on my mobile."], 0),
    # A refusal governed by "Tell Sam that" is the earlier request's content; one after "but" still cancels.
    (["Please take a message for Sam.", "Tell Sam that I don't want to leave a message on his mobile."], 0),
    (["Tell Sam that I can't make it but I don't want to leave a message."], None),
    # Every later refusal is examined: an independent one after a content refusal still cancels.
    (
        [
            "Tell Sam I can't make it Friday.",
            "Tell Sam that I don't want to leave a message on his mobile but I don't want to leave a message.",
        ],
        None,
    ),
    (
        [
            "Tell Sam I can't make it Friday. Tell Sam that I don't want to leave a message on his mobile"
            " but I don't want to leave a message."
        ],
        None,
    ),
    # A joining word with no subject or request after it keeps the refusal's scope, whatever adverb follows.
    (["I don't want to call and later leave a message."], None),
    (["I don't want to call and quickly leave a message."], None),
    (["I don't want to call and later could leave a message."], None),
    (["I don't want to call and then would leave a message."], None),
    # A pronoun that does not open the words after the joining word is an object, not a new subject.
    (["I don't want to call and ask you to take a message."], None),
    (["I don't want to call and let you take a message."], None),
    # A pronoun with a to-infinitive is the object of the earlier verb ("want ... you to"), not a new subject.
    (["I don't want Sam to call and you to leave a message."], None),
    (["I don't want to call and you to take a message."], None),
    # A comma before "or" keeps the refusal's scope over the coordinated verb; a new clause after it still asks.
    (["I don't want to call, or leave a message."], None),
    (["I don\u2019t want to call, or leave a message."], None),
    (["I don't want to call or leave a message."], None),
    (["Can you call Sam, or take a message?"], 0),
    (["Sam asked me to call, or could you take a message?"], 0),
    # A direct request after reported speech in the same clause still counts; reported speech alone does not.
    (["Sam asked me to leave a message but could you take a message for him?"], 0),
    (["Sam asked me to leave a message."], None),
    (["Sam asked me to leave a message but I don't want to leave one."], None),
    # Bare comma-list verbs keep the initial refusal; an explicit new request still asks.
    (["I don't want to call, leave a message, or send an email."], None),
    (["I don\u2019t want to call, leave a message, or send an email."], None),
    (["Can I leave a message?", "I don't want to call, leave a message, or send an email."], None),
    (["I want to call, leave a message, or send an email."], 0),
    (["I don't want to call, but can I leave a message?"], 0),
    (["I don't want to call, send an email, or leave a message."], None),
    (["I can't stay long, take a message for Sam."], None),
    # A fragment without a new subject stays in the refused list; an explicit new clause does not.
    (["I don't want to call, later leave a message, or send an email."], None),
    (["I don't want to call, to leave a message, or send an email."], None),
    (["I can't stay long, please send an email, or leave a message."], 0),
    (["I can't stay long, I can send an email, or leave a message."], 0),
    (["I can't stay long, can I send an email, or leave a message?"], 0),
    (["I don't want to call, so send an email, or leave a message."], 0),
    (["I don't want to call, so send an email, call, or leave a message."], 0),
    # Refusal scope does not depend on an Oxford comma before the final coordinator.
    (["I don't want to call, leave a message or send an email."], None),
    (["I don't want to call, leave a message and send an email."], None),
    # An unrelated prior negation does not refuse an independent or earlier standing request.
    (["I never got the email, take a message for Sam or Bob."], 0),
    (["I never got the email, take a message for Sam and Bob."], 0),
    (["Can I leave a message?", "I can't stay, leave a message or call him"], 0),
    # An inverted question is not a bare subject's incidental factual negation.
    (["Can I never call, leave a message, or send an email?"], None),
    # Prospective markers on either side of never and imperative refusals still cancel standing requests.
    (["I never will call, leave a message, or send an email."], None),
    (["Can I leave a message?", "Never call, leave a message, or send an email."], None),
    (["Can I leave a message?", "I will never call, leave a message, or send an email."], None),
    (["Can I leave a message?", "I never will call, leave a message, or send an email."], None),
    (["Can I leave a message?", "I won't call, text, or leave a message."], None),
    (["I never WILL call, leave a message, or send an email."], None),
]


@pytest.mark.parametrize("turns, index", CALLER_REQUEST_CASES)
def test_caller_message_request(turns, index):
    assert Engine._caller_message_request_index(turns) == index


@pytest.mark.asyncio
@pytest.mark.parametrize("turns, index", CALLER_REQUEST_CASES)
async def test_recovery_saves_only_for_a_standing_request(turns, index):
    session = _session()
    llm = _Recovering([_call()])
    engine = _engine(session)
    prior = [{"role": "user", "content": turn} for turn in turns[:-1]]
    result = await _recover(engine, session, llm, caller=turns[-1], prior=prior)
    if index is None:
        assert result is None and llm.requests == [] and engine.tool.calls == [] and engine.notes == []
    else:
        assert result["status"] == "success" and engine.tool.calls == [ARGS] and engine.notes == []
        assert len(llm.requests) == 1


@pytest.mark.asyncio
async def test_an_earlier_request_counts_and_the_tool_gets_the_callers_words():
    session = _session()
    seen = {}

    class _Recording(_SavingTool):
        async def execute(self, parameters, context):
            seen["user_input"] = context.user_input
            return await super().execute(parameters, context)

    engine = _engine(session, tool=_Recording())
    prior = [
        {"role": "user", "content": "Hi, is Jordan in?"},
        {"role": "assistant", "content": "Jordan is out today."},
        {"role": "user", "content": "Can I leave a message for Jordan?"},
        {"role": "assistant", "content": "Of course, go ahead."},
        {"role": "user", "content": "Please call me back about Saturday."},
    ]
    result = await _recover(engine, session, _Recovering([_call()]), caller="Please call me back about Saturday.", prior=prior)
    assert result["status"] == "success"
    assert seen["user_input"] == "Can I leave a message for Jordan? Please call me back about Saturday."


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", [[_call()], None])
async def test_a_call_that_moved_to_another_conversation_saves_nothing_and_says_nothing(raw):
    session = _session(conversation_id="first")
    engine = _engine(session)
    engine.session_store = _Store(_session(conversation_id="second"))  # back from an IVR under another Agent
    assert await _recover(engine, session, _Recovering(raw)) is None
    assert engine.tool.calls == [] and engine.notes == []


OTHER = {**ARGS, "message": "Please bring the spare keys."}


def _saved(params=ARGS, status="success"):
    return {"name": TOOL, "status": status, "params": params}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text, failed, tool_calls, stale",
    [
        (Engine.MESSAGE_RECOVERY_FAILED_NOTE, ARGS, [_saved()], True),  # the failed message itself was saved
        (Engine.MESSAGE_RECOVERY_FAILED_NOTE, ARGS, [_saved(OTHER)], False),  # a different message was saved
        (Engine.MESSAGE_RECOVERY_FAILED_NOTE, ARGS, [_saved({**ARGS, "message": "[REDACTED]"})], False),
        # A failed message that is literally the placeholder still doesn't match a redacted record of another one.
        (
            Engine.MESSAGE_RECOVERY_FAILED_NOTE, {"message": "***REDACTED***"},
            [{**_saved({"message": "***REDACTED***"}), "redacted_fields": ["message"]}], False,
        ),
        (Engine.MESSAGE_RECOVERY_FAILED_NOTE, None, [_saved()], False),  # no tool call came back: nothing to match
        (Engine.MESSAGE_RECOVERY_FAILED_NOTE, ARGS, [_saved(status="error")], False),
        (Engine.MESSAGE_RECOVERY_FAILED_NOTE, ARGS, [], False),
        ("Can I leave a message?", ARGS, [_saved()], False),
    ],
)
async def test_a_not_saved_note_is_dropped_only_when_that_message_was_saved_before_dispatch(
    text, failed, tool_calls, stale
):
    session = _session(tool_calls=tool_calls)
    engine = _engine(session)
    if failed:
        engine._message_recovery_failed_args["c1"] = failed
    assert await engine._message_recovery_note_is_stale("c1", text) is stale


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["no_tool_call", "tool_failed"])
async def test_a_failed_recovery_keeps_its_arguments_only_when_it_had_some(outcome):
    session = _session()

    class _Failing(_SavingTool):
        async def execute(self, parameters, context):
            return {"status": "error", "message": "failed"}

    engine = _engine(session, tool=_Failing())
    await _recover(engine, session, _Recovering(None if outcome == "no_tool_call" else [_call()]))
    assert engine.notes == [Engine.MESSAGE_RECOVERY_FAILED_NOTE]
    assert engine._message_recovery_failed_args == ({} if outcome == "no_tool_call" else {"c1": ARGS})


@pytest.mark.asyncio
async def test_only_one_recovery_per_call():
    session = _session()
    engine = _engine(session)
    assert await _recover(engine, session, _Recovering(None)) is None  # the first one fails
    llm = _Recovering([_call()])
    assert await _recover(engine, session, llm) is None  # a second claim turn gets no second recovery
    assert llm.requests == [] and engine.tool.calls == [] and engine.notes == [Engine.MESSAGE_RECOVERY_FAILED_NOTE]


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["error", "refused", "raises"])
async def test_a_failed_tool_tells_the_caller(outcome):
    session = _session()

    class _Failing(_SavingTool):
        async def execute(self, parameters, context):
            if outcome == "raises":
                raise RuntimeError("down")
            if outcome == "refused":
                return {"status": "success", "message": '{"ok": false}'}
            return {"status": "error", "message": "failed"}

    engine = _engine(session, tool=_Failing())
    await _recover(engine, session, _Recovering([_call()]))
    assert engine.notes == [Engine.MESSAGE_RECOVERY_FAILED_NOTE]


# ── Through the pipeline turn ──


SHORT_REPLY = "Message saved, Alex."


class _TakeMessage(Tool):
    def __init__(self):
        self.calls = []

    @property
    def definition(self):
        return ToolDefinition(
            name=TOOL,
            description="Save a message",
            category=ToolCategory.BUSINESS,
            parameters=[ToolParameter(name="message", type="string", description="text", required=True)],
        )

    async def execute(self, parameters, context):
        self.calls.append(dict(parameters))
        return {"status": "success", "message": "saved"}


class _ClaimOnlyLLM(LLMComponent):
    def __init__(self, recovered):
        self.recovered = recovered
        self.generated = 0
        self.recovery_requests = []

    async def generate(self, call_id, transcript, context, options):
        self.generated += 1
        return LLMResponse(text=SHORT_REPLY, tool_calls=[], metadata={"finish_reason": "stop"})

    async def recover_tool_call(self, call_id, transcript, context, options, tool_name):
        self.recovery_requests.append(tool_name)
        return self.recovered


async def _start_runner(monkeypatch, llm, call_id="call-message", tools_cfg=CFG, **llm_options):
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
    stt = _ResultStreamingStubSTT()
    resolution = _StubResolution(
        stt_adapter=stt, stt_options={"streaming": True, "chunk_ms": 80}, llm_adapter=llm, tts_adapter=_SilentTTS()
    )
    resolution.llm_options.update(llm_options)
    monkeypatch.setattr(engine.pipeline_orchestrator, "get_pipeline", lambda *a, **k: resolution)
    monkeypatch.setattr(
        engine.transport_orchestrator,
        "get_context_config",
        lambda *a, **k: SimpleNamespace(
            prompt=None, greeting=None, tools=[TOOL], in_call_http_tools={}, disable_global_in_call_tools=[]
        ),
    )
    engine.ari_client.set_channel_var = AsyncMock(return_value=True)
    session = CallSession(call_id=call_id, caller_channel_id=call_id)
    session.pipeline_name = "p"
    session.context_name = "ctx"
    session.allowed_tools = [TOOL]
    session.tool_runtime_config = {"tools": tools_cfg}  # the call's captured snapshot
    tool = _TakeMessage()
    registry = ToolRegistry.isolated()
    registry.register_instance(tool)
    session.tool_runtime_registry = registry
    await engine.session_store.upsert_call(session)
    await engine._ensure_pipeline_runner(session, forced=True)
    await asyncio.wait_for(stt.started.wait(), timeout=2)
    return engine, session, stt, tool


@pytest.mark.asyncio
async def test_turn_runs_the_recovered_tool_once_with_no_follow_up_reply(monkeypatch):
    llm = _ClaimOnlyLLM([_call(args={"message": "Call me back about Saturday."})])
    engine, session, stt, tool = await _start_runner(monkeypatch, llm)
    await stt.results.put(ASK)
    for _ in range(250):
        if tool.calls:
            break
        await asyncio.sleep(0.02)
    await asyncio.sleep(0.2)
    assert tool.calls == [{"message": "Call me back about Saturday."}]
    assert llm.recovery_requests == [TOOL] and llm.generated == 1  # no continuation reply after the tool
    replies = [m["content"] for m in session.conversation_history if m["role"] == "assistant"]
    assert replies == [SHORT_REPLY]
    await engine._cleanup_call("call-message")


@pytest.mark.asyncio
@pytest.mark.parametrize('raw', [[_call()], None])
async def test_recovery_never_borrows_a_replacement_conversation(raw):
    original=_session();replacement=_session()
    engine=_engine(original)
    class Replaced(_Recovering):
        async def recover_tool_call(self,*args):
            engine.session_store.session=replacement
            return raw
    assert await _recover(engine,original,Replaced(raw)) is None
    assert engine.tool.calls==[] and engine.notes==[]


@pytest.mark.asyncio
async def test_post_hangup_save_keeps_original_context_without_resurrecting_session():
    original=_session();engine=_engine(original)
    engine.session_store=_Store(None)
    engine.session_store.upsert_call=AsyncMock(side_effect=AssertionError('Must not resurrect retired call'))
    class OriginalOwner(_SavingTool):
        async def execute(self,parameters,context):
            assert context.expected_session is original
            return await super().execute(parameters,context)
    engine.tool=OriginalOwner()
    assert (await _recover(engine,original,_Recovering([_call()])))['status']=='success'
    engine.session_store.upsert_call.assert_not_awaited()
    assert engine.notes==[]


@pytest.mark.asyncio
async def test_failed_post_hangup_recovery_cannot_queue_a_live_turn():
    original=_session();engine=_engine(original);engine.session_store=_Store(None)
    assert await _recover(engine,original,_Recovering(None)) is None
    assert engine.notes==[] and engine.tool.calls==[]


SAVED = {"message": "Call me back about Saturday."}


def _queue_failed_note(engine, session, args=SAVED):
    """What a recovery that failed to save ``args`` leaves behind."""
    engine._message_recovery_failed_args[session.call_id] = args
    engine._queue_pipeline_transcript(session, Engine.MESSAGE_RECOVERY_FAILED_NOTE, None)


class _TranscriptLLM(LLMComponent):
    def __init__(self):
        self.transcripts = []

    async def generate(self, call_id, transcript, context, options):
        self.transcripts.append(transcript)
        return LLMResponse(text="Okay.", tool_calls=[], metadata={"finish_reason": "stop"})


@pytest.mark.asyncio
@pytest.mark.parametrize("saved", [True, False])
async def test_a_pending_not_saved_note_is_dropped_at_the_flush_when_the_save_landed(monkeypatch, saved):
    llm = _TranscriptLLM()
    # High thresholds keep the note pending until the flush timer sends it.
    engine, session, _stt, _tool = await _start_runner(
        monkeypatch, llm, call_id="call-flush", aggregation_min_words=1000, aggregation_min_chars=10000,
        aggregation_timeout_sec=0.3,
    )
    _queue_failed_note(engine, session)
    engine._queue_pipeline_transcript(session, "Hello?", None)
    await asyncio.sleep(0.05)
    if saved:  # the in-flight save succeeds while the note waits for the flush
        session.tool_calls.append(_saved(SAVED))
    for _ in range(100):
        if llm.transcripts:
            break
        await asyncio.sleep(0.02)
    expected = "Hello?" if saved else f"{Engine.MESSAGE_RECOVERY_FAILED_NOTE} Hello?"
    assert llm.transcripts == [expected]
    await engine._cleanup_call("call-flush")


async def _start_watched_runner(monkeypatch, llm, call_id):
    engine, session, _stt, _tool = await _start_runner(
        monkeypatch, llm, call_id=call_id, aggregation_min_words=1000, aggregation_min_chars=10000,
        aggregation_timeout_sec=0.3,
    )
    await engine.no_input_watchdog.register(call_id, NoInputPolicy(), is_outbound=False)
    await engine.no_input_watchdog.mark_ready(call_id)
    return engine, session


@pytest.mark.asyncio
@pytest.mark.parametrize("caller_text", [None, "Hello?"])
async def test_a_dropped_note_releases_the_watchdog_unless_caller_text_remains(monkeypatch, caller_text):
    llm = _TranscriptLLM()
    engine, session = await _start_watched_runner(monkeypatch, llm, "call-watch")
    _queue_failed_note(engine, session)
    if caller_text:
        engine._queue_pipeline_transcript(session, caller_text, None)
    await asyncio.sleep(0.05)
    assert engine.no_input_watchdog.snapshot("call-watch")["processing"] is True
    session.tool_calls.append(_saved(SAVED))  # the same message's save lands before the flush
    await asyncio.sleep(0.6)
    state = engine.no_input_watchdog.snapshot("call-watch")
    if caller_text:  # the caller's words still get their turn, which owns the watchdog until it answers
        assert llm.transcripts == [caller_text]
    else:
        assert llm.transcripts == []
        assert state["processing"] is False and state["deadline"] is not None  # inactivity timing resumed
    await engine._cleanup_call("call-watch")


@pytest.mark.asyncio
async def test_a_dropped_note_keeps_the_watchdog_paused_while_another_turn_runs(monkeypatch):
    gate = asyncio.Event()

    class _SlowLLM(_TranscriptLLM):
        async def generate(self, call_id, transcript, context, options):
            self.transcripts.append(transcript)
            await gate.wait()
            return LLMResponse(text="Okay.", tool_calls=[], metadata={"finish_reason": "stop"})

    llm = _SlowLLM()
    engine, session = await _start_watched_runner(monkeypatch, llm, "call-busy")
    engine._queue_pipeline_transcript(session, "Hello?", None)
    for _ in range(50):  # the flush starts the caller's turn, which is still thinking
        if llm.transcripts:
            break
        await asyncio.sleep(0.02)
    _queue_failed_note(engine, session)
    await asyncio.sleep(0.05)
    session.tool_calls.append(_saved(SAVED))
    await asyncio.sleep(0.5)  # the note's own flush drops it
    assert llm.transcripts == ["Hello?"]
    assert engine.no_input_watchdog.snapshot("call-busy")["processing"] is True
    gate.set()
    await engine._cleanup_call("call-busy")



OFF = {"message_recovery": {"enabled": False, "tool": TOOL}}


class _StreamingClaimOnlyLLM(_ClaimOnlyLLM):
    supports_streaming = True

    def __init__(self, recovered):
        super().__init__(recovered)
        self._finish_reason_by_call = {}
        self._pending_tool_calls_by_call = {}
        self.streamed = 0

    async def generate_stream(self, call_id, transcript, context, options):
        self.generated += 1
        self.streamed += 1
        self._pending_tool_calls_by_call[call_id] = []
        self._finish_reason_by_call[call_id] = "stop"
        yield SHORT_REPLY


@pytest.mark.asyncio
@pytest.mark.parametrize("streaming", [False, True])
async def test_recovery_off_turns_make_no_forced_request_or_save(monkeypatch, streaming):
    llm = (_StreamingClaimOnlyLLM if streaming else _ClaimOnlyLLM)([_call()])
    engine, session, stt, tool = await _start_runner(monkeypatch, llm, call_id="call-off", tools_cfg=OFF)
    await stt.results.put(ASK)
    for _ in range(100):
        if any(m["role"] == "assistant" for m in session.conversation_history):
            break
        await asyncio.sleep(0.02)
    await asyncio.sleep(0.2)
    assert [m["content"] for m in session.conversation_history if m["role"] == "assistant"] == [SHORT_REPLY]
    assert [m["content"] for m in session.conversation_history if m["role"] == "user"] == [ASK]
    assert llm.generated == 1 and llm.recovery_requests == [] and tool.calls == []
    assert getattr(llm, "streamed", 0) == (1 if streaming else 0)  # the reply came through the path under test
    await engine._cleanup_call("call-off")


@pytest.mark.asyncio
@pytest.mark.parametrize("captured, dropped", [(CFG, True), (OFF, False)])
async def test_the_stale_note_hook_follows_the_calls_captured_setting(monkeypatch, captured, dropped):
    llm = _TranscriptLLM()
    engine, session, _stt, tool = await _start_runner(
        monkeypatch, llm, call_id="call-captured", tools_cfg=captured, aggregation_min_words=1000,
        aggregation_min_chars=10000, aggregation_timeout_sec=0.3,
    )
    # A global edit mid-call flips recovery the other way; the call keeps the setting it started with.
    flipped = OFF if captured is CFG else CFG
    engine._tool_generation = SimpleNamespace(config={"tools": flipped})
    _queue_failed_note(engine, session)
    engine._queue_pipeline_transcript(session, "Hello?", None)
    await asyncio.sleep(0.05)
    session.tool_calls.append(_saved(SAVED))
    for _ in range(100):
        if llm.transcripts:
            break
        await asyncio.sleep(0.02)
    assert llm.transcripts == (["Hello?"] if dropped else [f"{Engine.MESSAGE_RECOVERY_FAILED_NOTE} Hello?"])
    assert tool.calls == []
    await engine._cleanup_call("call-captured")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failed_args, saved_args, redaction, dropped",
    [
        (SAVED, SAVED, "off", True),  # the failed message itself was saved
        (SAVED, {"message": "Please bring the spare keys."}, "off", False),  # a different message was saved
        (SAVED, SAVED, "strict", False),  # the record hides the message, so it can't be shown to be the same one
        # A failed message equal to the placeholder must not match a different message's redacted record.
        ({"message": "***REDACTED***"}, {"message": "Please bring the spare keys."}, "strict", False),
    ],
)
async def test_a_failed_recovery_note_survives_a_different_save_while_it_waits(
    monkeypatch, failed_args, saved_args, redaction, dropped
):
    llm = _TranscriptLLM()
    # Cleanup skips a call id it has already cleaned up, so each case gets its own.
    call_id = f"call-ab-{redaction}-{dropped}-{len(failed_args['message'])}-{len(saved_args['message'])}"
    engine, session, _stt, tool = await _start_runner(
        monkeypatch, llm, call_id=call_id, aggregation_min_words=1000, aggregation_min_chars=10000,
        aggregation_timeout_sec=0.3,
    )
    tool.execute = AsyncMock(return_value={"status": "error", "message": "failed"})
    # A: the forced recovery runs the tool, which fails, so the note is queued.
    recover = AsyncMock(return_value=[_call(args=failed_args)])
    assert (await engine._run_message_recovery(call_id, session, recover, TOOL, ASK, {}, {}, 1.0))["status"] == "error"
    engine._queue_pipeline_transcript(session, "Hello?", None)
    await asyncio.sleep(0.05)
    # B: an ordinary turn's save is recorded while the note waits for the flush.
    await record_in_call_tool_result(
        expected_session=session, session_store=engine.session_store, call_id=call_id, tool_call_id="b",
        tool_name=TOOL, parameters=saved_args, result={"status": "success", "message": "saved"},
        redaction_mode=redaction,
    )
    for _ in range(100):
        if llm.transcripts:
            break
        await asyncio.sleep(0.02)
    assert llm.transcripts == (["Hello?"] if dropped else [f"{Engine.MESSAGE_RECOVERY_FAILED_NOTE} Hello?"])
    await engine._cleanup_call(call_id)
    assert call_id not in engine._message_recovery_failed_args
