"""One-shot ephemeral state is locked, bounded and retired on every terminal path."""

import asyncio
from threading import get_ident
from unittest.mock import AsyncMock

import pytest

from src.core.session_store import SessionStore
from test_admission import fixture, ATTEMPT, BOUND, event


@pytest.mark.asyncio
async def test_runtime_capacity_does_not_evict_an_active_call_and_snapshots_are_isolated(
    monkeypatch,
):
    import src.core.session_store as module

    monkeypatch.setattr(module, "MAX_ONESHOT_RUNTIME", 2, raising=False)
    store = SessionStore()
    assert await store.update_oneshot(
        "one", override={"greeting": "First"}, originated=True
    )
    assert await store.update_oneshot("two", originated=True)
    assert not await store.update_oneshot("three", originated=True)
    snapshot = await store.oneshot("one")
    snapshot["override"]["greeting"] = "Changed outside lock"
    assert (await store.oneshot("one"))["override"]["greeting"] == "First"
    await store.pop_oneshot("two")
    assert await store.update_oneshot("three", originated=True)


@pytest.mark.asyncio
async def test_destroyed_startup_cannot_resurrect_private_overrides():
    store = SessionStore()
    token = await store.claim_oneshot_start(ATTEMPT)
    assert token and await store.claim_oneshot_start(ATTEMPT) is None
    await store.pop_oneshot(ATTEMPT)
    assert not await store.update_oneshot(ATTEMPT, token=token, override=dict(BOUND))
    await store.end_oneshot_start(ATTEMPT, token)
    assert await store.oneshot(ATTEMPT) is None


@pytest.mark.asyncio
async def test_failed_setup_releases_private_state_without_waiting_for_destroyed_event(
    fixture,
):
    e, jobs, _, admission = fixture
    e._handle_caller_stasis_start_hybrid.side_effect = RuntimeError(
        "fixture setup failed"
    )
    await e._handle_stasis_start(event())
    assert await e.session_store.oneshot(ATTEMPT) is None
    jobs.finish.assert_called_once_with(ATTEMPT, "failed", channel_id=ATTEMPT)
    assert not any(
        name.startswith("_oneshot_") and isinstance(value, (dict, set))
        for name, value in vars(e).items()
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("busy,delay", [(False, 10), (True, 1)])
async def test_dispatcher_backs_off_idle_and_remains_responsive_to_demand(
    fixture, monkeypatch, busy, delay
):
    e, _, _, admission = fixture
    observed = []

    async def poll(engine):
        observed.append(engine)
        return busy

    async def wait(awaitable, *, timeout):
        # W3 waits on a coalesced wake event with the same fallback cadence.
        awaitable.close()
        observed.append(timeout)
        raise asyncio.CancelledError()

    monkeypatch.setattr(admission, "poll_once", poll)
    monkeypatch.setattr(admission.asyncio, "wait_for", wait)
    with pytest.raises(asyncio.CancelledError):
        await admission.run(e)
    assert observed == [e, delay]


@pytest.mark.asyncio
async def test_session_cleanup_scrubs_frozen_text_but_preserves_external_transfer_cap():
    from src.core.models import CallSession

    store = SessionStore()
    session = CallSession(call_id=ATTEMPT, caller_channel_id=ATTEMPT)
    await store.upsert_call(session)
    timer = asyncio.create_task(asyncio.Event().wait())
    try:
        await store.update_oneshot(
            ATTEMPT, originated=True, override=dict(BOUND), answered=True
        )
        await store.replace_oneshot_cap(ATTEMPT, timer)
        await store.remove_call(ATTEMPT)
        state = await store.oneshot(ATTEMPT)
        assert (
            state.get("override") is None
            and state["cap"] is timer
            and not timer.cancelled()
        )
    finally:
        timer.cancel()
        await asyncio.gather(timer, return_exceptions=True)
        await store.clear_oneshots()


@pytest.mark.asyncio
async def test_final_persona_hash_reads_database_off_event_loop(fixture, monkeypatch):
    from src.core.models import CallSession
    from src.engine import Engine
    from types import SimpleNamespace

    e, jobs, _, _ = fixture
    await e.session_store.update_oneshot(ATTEMPT, override=dict(BOUND))
    e.transport_orchestrator = SimpleNamespace(
        agent_store=None, get_context_config=lambda *args: object()
    )
    e._save_session = AsyncMock()
    monkeypatch.setattr("src.engine.agent_selector", lambda *args: ("desk", "ai_agent"))
    loop_thread = get_ident()
    reads = []

    def read(slug):
        reads.append(get_ident())
        raise ValueError("fixture agent removed")

    jobs.agent_row.side_effect = read
    session = CallSession(
        call_id=ATTEMPT, caller_channel_id=ATTEMPT, oneshot_attempt_id=ATTEMPT
    )
    with pytest.raises(ValueError, match="Approved outbound agent changed"):
        await Engine._resolve_audio_profile(e, session, ATTEMPT)
    assert reads and all(thread != loop_thread for thread in reads)


@pytest.mark.asyncio
async def test_capacity_refusal_releases_new_primary_without_tearing_down_duplicate_start(
    fixture, monkeypatch
):
    import src.core.session_store as module

    e, jobs, _, _ = fixture
    monkeypatch.setattr(module, "MAX_ONESHOT_RUNTIME", 0)
    await e._handle_stasis_start(event())
    e.ari_client.hangup_channel.assert_awaited_once_with(ATTEMPT)
    e._handle_caller_stasis_start_hybrid.assert_not_awaited()
    jobs.admit.assert_not_called()


@pytest.mark.asyncio
async def test_destroy_during_metadata_read_blocks_late_caller_start(fixture):
    e, jobs, _, admission = fixture
    read_started = asyncio.Event()
    release = asyncio.Event()
    original = e.ari_client.send_command.side_effect

    async def delayed(method, path, **kwargs):
        if kwargs.get("params", {}).get("variable") == "AAVA_ONESHOT":
            read_started.set()
            await release.wait()
        return await original(method, path, **kwargs)

    e.ari_client.send_command.side_effect = delayed
    task = asyncio.create_task(e._handle_stasis_start(event()))
    await read_started.wait()
    await admission.channel_destroyed(e, ATTEMPT, {"cause": 16})
    release.set()
    await task
    assert await e.session_store.oneshot(ATTEMPT) is None
    e._handle_caller_stasis_start_hybrid.assert_not_awaited()


@pytest.mark.asyncio
async def test_unconfirmed_failed_start_keeps_only_cap_then_retires_at_deadline(
    fixture,
):
    e, jobs, _, admission = fixture
    e.ari_client.hangup_channel.return_value = False
    e._handle_caller_stasis_start_hybrid.side_effect = RuntimeError(
        "fixture failed startup"
    )
    await e._handle_stasis_start(event())
    state = await e.session_store.oneshot(ATTEMPT)
    assert state.get("override") is None and state["cap"] and not state["cap"].done()
    await admission.expire(e, ATTEMPT)
    assert await e.session_store.oneshot(ATTEMPT) is None
    jobs.finish.assert_not_called()


@pytest.mark.asyncio
async def test_real_poll_hints_idle_and_new_durable_demand(fixture):
    e, jobs, _, admission = fixture
    jobs.pending_dispatches.return_value = []
    assert await admission.poll_once(e) is False
    jobs.pending_dispatches.return_value = [dict(BOUND)]
    try:
        assert await admission.poll_once(e) is True
        assert e.ari_client.send_command.await_count == 1
    finally:
        await admission.close(e)


@pytest.mark.asyncio
async def test_released_oneshot_cannot_fall_back_to_ordinary_persona(fixture):
    from src.core.models import CallSession
    from src.engine import Engine

    engine, _, _, _ = fixture
    session = CallSession(
        call_id=ATTEMPT, caller_channel_id=ATTEMPT, oneshot_attempt_id=ATTEMPT
    )
    engine.transport_orchestrator = None
    with pytest.raises(ValueError, match="Approved outbound call was released"):
        await Engine._resolve_audio_profile(engine, session, ATTEMPT)
