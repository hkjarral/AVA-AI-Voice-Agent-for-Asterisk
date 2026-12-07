"""Live call card moments: published off the audio path, debounced, never blocking."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from src.core.call_moments import CallMoments
from src.core.models import CallSession
from src.engine import Engine
from src.live_status_publisher import LiveStatusPublisherConfig


def _moments(posts, *, token="fixture-token"):
    config = LiveStatusPublisherConfig(source="ai_engine", admin_url="http://admin.invalid", token=token)
    return CallMoments(config, post=lambda *args: posts.append(args), debounce=0.01)


async def _drain(moments):
    if moments._task is not None:
        await moments._task


async def test_note_returns_immediately_and_one_post_carries_the_latest_phase():
    posts = []
    moments = _moments(posts)
    assert moments.note("chan-1", "ringing", {"caller_number": "555-0101", "called_number": "555-0199"}) is None
    moments.note("chan-1", "answered", {"agent": "front-desk"})
    assert posts == []  # Nothing is sent from the caller's stack.
    await _drain(moments)
    [(endpoint, payload, token, _)] = posts
    assert endpoint == "http://admin.invalid/api/system/live-status/call-moments" and token == "fixture-token"
    assert payload == {"moments": [{"call": "chan-1", "phase": "answered", "answered": True,
                                    "caller_number": "555-0101", "called_number": "555-0199",
                                    "agent": "front-desk"}]}


async def test_end_is_sent_only_for_announced_calls_and_carries_whether_ava_answered():
    posts = []
    moments = _moments(posts)
    moments.note("never-announced", "ended")
    moments.note("chan-2", "ringing")
    await _drain(moments)
    moments.note("chan-2", "ended")
    await _drain(moments)
    assert [p[1]["moments"] for p in posts] == [
        [{"call": "chan-2", "phase": "ringing", "answered": False}],
        [{"call": "chan-2", "phase": "ended", "answered": False}],
    ]


async def test_resolver_can_drop_a_call_and_failures_are_swallowed():
    posts = []
    moments = _moments(posts)

    async def outbound():
        return None

    moments.note("chan-3", "answered", resolve=outbound)
    await _drain(moments)
    moments.note("chan-3", "ended")
    await _drain(moments)
    assert posts == []

    def broken(*_):
        raise OSError("admin unreachable")

    failing = CallMoments(moments.config, post=broken, debounce=0.01)
    failing.note("chan-4", "ringing")
    await _drain(failing)  # Logged, never raised.


async def test_disabled_without_a_push_token():
    posts = []
    moments = _moments(posts, token="")
    moments.note("chan-5", "ringing")
    assert moments._task is None and posts == []


async def test_engine_announces_inbound_ringing_but_not_internal_calls():
    engine = Engine.__new__(Engine)
    engine._pre_stasis_channels = set()
    engine._called_number_cache = {}
    engine._publish_live_status_soon = Mock()
    engine._note_call_moment = Mock()
    channel = {"id": "chan-6", "name": "PJSIP/fixture-trunk-0001",
               "caller": {"number": "555-0101", "name": "Pat Example"}}
    await engine._handle_channel_varset({"channel": channel, "variable": "SOME_VAR", "value": "x"})
    engine._note_call_moment.assert_not_called()
    await engine._handle_channel_varset({"channel": channel, "variable": "__FROM_DID", "value": "555-0199"})
    engine._note_call_moment.assert_called_once_with("chan-6", "ringing", {
        "caller_number": "555-0101", "caller_name": "Pat Example", "called_number": "555-0199"})


async def test_engine_admission_notes_answered_and_resolves_the_agent_later():
    engine = Engine.__new__(Engine)
    session = CallSession(call_id="chan-7", caller_channel_id="chan-7", caller_number="555-0101")
    engine.session_store = SimpleNamespace(upsert_call=AsyncMock(return_value=True),
                                           get_by_call_id=AsyncMock(return_value=session))
    engine.conversation_coordinator = None
    engine._publish_live_status_soon = Mock()
    engine.call_moments = Mock()
    await engine._save_session(session, new=True)
    call, phase, _ = engine.call_moments.note.call_args.args
    assert (call, phase) == ("chan-7", "answered")
    session.context_name = "front-desk"
    facts = await engine.call_moments.note.call_args.kwargs["resolve"]()
    assert facts["agent"] == "front-desk" and facts["caller_number"] == "555-0101"

    outbound = CallSession(call_id="chan-8", caller_channel_id="chan-8", is_outbound=True)
    engine.call_moments.reset_mock()
    await engine._save_session(outbound, new=True)
    engine.call_moments.note.assert_not_called()
    session.routing_method = "system_phone"
    assert await engine._answered_moment_facts("chan-7") is None
