# SPDX-License-Identifier: Elastic-2.0
"""Ownership and restart contracts for the optional package."""
import asyncio
import threading
from unittest.mock import AsyncMock

import pytest

from ava_bot.harness.agent import Agent
from ava_bot.harness.store import AsyncStore


@pytest.mark.asyncio
async def test_cancelled_store_call_is_settled_before_reuse():
    entered, release = threading.Event(), threading.Event()

    class Store:
        def write(self):
            entered.set()
            release.wait(2)

    store = AsyncStore(Store())
    task = asyncio.create_task(store.write())
    await asyncio.to_thread(entered.wait, 1)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    settle = asyncio.create_task(store.settle())
    await asyncio.sleep(0)
    assert not settle.done()
    release.set()
    await settle


@pytest.mark.asyncio
async def test_agent_cleanup_awaits_outbox_and_turn_finalizers():
    agent = Agent(None, object(), object())
    finished = []

    async def work():
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0)
            finished.append(True)

    agent.outbox_task = asyncio.create_task(work())
    agent.tasks['turn'] = asyncio.create_task(work())
    await asyncio.sleep(0)
    await agent.cleanup()
    assert finished == [True, True]
    assert not agent.ready


@pytest.mark.asyncio
async def test_supervisor_restarts_only_dead_harness_and_orders_shutdown(tmp_path):
    from ava_bot.supervisor import Supervisor
    stop = asyncio.Event()
    calls = []

    async def channels(end):
        calls.append('channels_start')
        await end.wait()
        calls.append('channels_close')

    async def harness(end):
        calls.append('harness_start')
        if calls.count('harness_start') == 1:
            raise RuntimeError('synthetic')
        stop.set()
        await end.wait()
        calls.append('harness_close')

    supervisor = Supervisor(channels, harness, alive=tmp_path/'alive',
                            status=tmp_path/'status', backoff=(0,))
    await supervisor.run(stop)
    assert calls == ['channels_start', 'harness_start', 'harness_start',
                     'channels_close', 'harness_close']
    assert supervisor.states['harness']['restarts'] == 1
    assert not (tmp_path/'alive').exists()


@pytest.mark.asyncio
async def test_permanently_dead_harness_does_not_publish_heartbeat(tmp_path):
    from ava_bot.supervisor import Supervisor
    stop = asyncio.Event()
    attempts = 0

    async def channels(end):
        await end.wait()

    async def harness(end):
        nonlocal attempts
        attempts += 1
        if attempts == 3:
            stop.set()
        raise RuntimeError('dead')

    supervisor = Supervisor(channels, harness, alive=tmp_path/'alive',
                            status=tmp_path/'status', backoff=(0,))
    await supervisor.run(stop)
    assert attempts == 3
    assert supervisor.states['harness']['restarts'] == 3


@pytest.mark.asyncio
async def test_quiesce_keeps_peer_open_for_inflight_send():
    from ava_bot.channels.managed import ManagedChannel
    peer = AsyncMock()
    channel = ManagedChannel(peer)
    await channel.quiesce()
    await channel.send_text('synthetic', 'answer')
    peer.close.assert_not_awaited()
    peer.send.assert_awaited_once_with('synthetic', 'answer')


@pytest.mark.asyncio
async def test_replaced_turn_remains_owned_until_finalizer_finishes():
    agent = Agent(None, object(), object())
    finalized = []

    async def body(turn):
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0)
            finalized.append(turn)

    old = agent._spawn('same', body)
    await asyncio.sleep(0)
    agent.tasks.pop('same')
    old.cancel()
    await agent.cleanup()
    assert old.done()
    assert finalized == ['same']


@pytest.mark.asyncio
async def test_cleanup_deadline_keeps_unsafe_generation_from_reopening(monkeypatch):
    agent = Agent(None, object(), object())
    entered = asyncio.Event()
    release = asyncio.Event()

    async def stubborn():
        entered.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await release.wait()

    task = asyncio.create_task(stubborn())
    agent.tasks['turn'] = task
    await entered.wait()
    real_wait = asyncio.wait

    async def deadline(tasks, timeout):
        assert timeout == 15
        return await real_wait(tasks, timeout=0)

    monkeypatch.setattr(asyncio, 'wait', deadline)
    try:
        with pytest.raises(RuntimeError, match='harness_tasks_did_not_stop'):
            await agent.cleanup()
        assert not agent.ready
        assert not task.done()
    finally:
        release.set()
        await task


def ready_state(tmp_path, *, kind='initialize'):
    import json
    state = tmp_path/'harness'
    state.mkdir()
    (state/'.intent.json').write_text(json.dumps({'agent': {'installed': True}}))
    receipt = dict(receipt_version=1, operation_id='operation', kind=kind,
                   direction='forward', epoch=1, install_id='synthetic',
                   authoritative='harness', destination=str(state),
                   manifest_sha256=None if kind == 'initialize' else 'a'*64,
                   journal_completed_at=100, written_at=101)
    marker = '.initialized.json' if kind == 'initialize' else '.migrated.json'
    (state/marker).write_text(json.dumps(receipt))
    (tmp_path/'harness.ready.json').write_text(json.dumps(receipt))
    return state, receipt, marker


@pytest.mark.parametrize('kind', ['initialize', 'migrate'])
def test_valid_committed_handoff_starts(tmp_path, kind):
    from ava_bot.startup import harness_startup
    state, _, _ = ready_state(tmp_path, kind=kind)
    assert harness_startup(state, enabled='true') is True


@pytest.mark.parametrize('mutation,reason', [
    ('missing', 'receipt_unreadable'), ('epoch', 'marker_mismatch'),
    ('marker', 'marker_unreadable'), ('destination', 'receipt_destination'),
    ('authoritative', 'receipt_authoritative'),
])
def test_handoff_fails_closed(tmp_path, mutation, reason):
    import json
    from ava_bot.startup import harness_startup, StartupBlocked
    state, receipt, marker = ready_state(tmp_path)
    if mutation == 'missing':
        (tmp_path/'harness.ready.json').unlink()
    elif mutation == 'marker':
        (state/marker).unlink()
    else:
        receipt[mutation] = {'epoch': 2, 'destination': '/wrong', 'authoritative': 'legacy'}[mutation]
        (tmp_path/'harness.ready.json').write_text(json.dumps(receipt))
    with pytest.raises(StartupBlocked, match=reason):
        harness_startup(state, enabled='true')


def test_bot_only_and_environment_off_do_not_open_harness(tmp_path):
    import json
    from ava_bot.startup import harness_startup
    state, _, _ = ready_state(tmp_path)
    (state/'.intent.json').write_text(json.dumps({'agent': {'installed': False}}))
    (tmp_path/'harness.ready.json').unlink()
    assert harness_startup(state, enabled='true') is False
    assert harness_startup(state, enabled='false') is False


@pytest.mark.asyncio
async def test_receipt_invalidation_prevents_inprocess_restart(tmp_path):
    from ava_bot.startup import harness_startup
    from ava_bot.supervisor import Supervisor
    state, _, _ = ready_state(tmp_path)
    stop, channels_up = asyncio.Event(), asyncio.Event()
    starts = []

    async def channels(end):
        channels_up.set()
        await end.wait()

    async def harness(end):
        starts.append(True)
        (tmp_path/'harness.ready.json').unlink()
        raise RuntimeError('synthetic_failure')

    supervisor = Supervisor(channels, harness, alive=tmp_path/'alive',
                            status=tmp_path/'status', backoff=(0,),
                            harness_gate=lambda: harness_startup(state, enabled='true'))
    task = asyncio.create_task(supervisor.run(stop))
    try:
        async with asyncio.timeout(2):
            while supervisor.states['harness']['state'] != 'blocked':
                await asyncio.sleep(0)
        assert starts == [True]
        assert channels_up.is_set()
        assert supervisor.states['channels']['state'] == 'running'
        assert supervisor.states['harness']['reason'] == 'receipt_unreadable'
    finally:
        stop.set()
        await task


@pytest.mark.asyncio
async def test_restart_backoff_caps_at_sixty_and_resets_after_healthy_ten_minutes(tmp_path, monkeypatch):
    from ava_bot.supervisor import Supervisor
    stop = asyncio.Event()
    clock = [0]
    delays = []
    calls = 0

    async def body(end):
        nonlocal calls
        calls += 1
        if calls == 8:
            supervisor.healthy_since['harness'] = 1
            clock[0] = 601
        if calls == 9:
            stop.set()
        raise RuntimeError('synthetic')

    async def wait_for(awaitable, delay):
        awaitable.close()
        delays.append(delay)
        raise TimeoutError

    supervisor = Supervisor(None, body, status=tmp_path/'status', clock=lambda: clock[0])
    supervisor.stop = stop
    monkeypatch.setattr(asyncio, 'wait_for', wait_for)
    await supervisor.module('harness', body, asyncio.Event())
    assert delays == [1, 2, 5, 10, 30, 60, 60, 1, 2]


@pytest.mark.asyncio
async def test_shutdown_quiesces_harness_before_channel_drain(tmp_path):
    from ava_bot.supervisor import Supervisor
    stop = asyncio.Event()
    order = []

    async def channels(end):
        stop.set()
        await end.wait()
        order.append('channel_drain')

    async def harness(end):
        await end.wait()
        order.append('harness_cleanup')

    supervisor = Supervisor(channels, harness, alive=tmp_path/'alive', status=tmp_path/'status',
                            quiesce_harness=lambda: order.append('listener_503'))
    await supervisor.run(stop)
    assert order[0] == 'listener_503'
    assert order[1] == 'channel_drain'


@pytest.mark.asyncio
async def test_quiesce_drains_native_acknowledged_queue_behind_active_handler():
    from types import SimpleNamespace
    from ava_bot.channels.managed import ManagedChannel, EventDelivery
    from ava_bot.channels.base import Capabilities
    incoming = asyncio.Queue()
    active, release, queued_ack = asyncio.Event(), asyncio.Event(), asyncio.Event()
    processed = []

    class Peer:
        async def connect(self): pass
        async def receive(self): return await incoming.get()
        async def close(self): pass

    channel = ManagedChannel(Peer())
    channel.capabilities = Capabilities(False, False, False, False)
    channel.name = 'synthetic'

    async def handler(event):
        if event.number == 1:
            active.set()
            await release.wait()
        processed.append(event.number)

    async def ack(): queued_ack.set()
    await channel.start(handler)
    try:
        now = channel._clock() + 1
        for number in (1, 2):
            event = SimpleNamespace(user='same', conversation='room', group=None, number=number)
            await incoming.put(EventDelivery(str(number), now, False, event, ack))
        await active.wait()
        await queued_ack.wait()
        await asyncio.sleep(0)
        assert channel._work.size == 2
        await channel.quiesce()
        drained = asyncio.create_task(channel.drain())
        await asyncio.sleep(0)
        assert not drained.done()
        release.set()
        await asyncio.wait_for(drained, 1)
        assert processed == [1, 2]
    finally:
        await channel.stop()


@pytest.mark.asyncio
async def test_quiesce_drains_acknowledgment_in_flight_before_queue_handoff():
    from types import SimpleNamespace
    from ava_bot.channels.managed import ManagedChannel, SenderWork, EventDelivery
    from ava_bot.channels.base import Capabilities
    channel = ManagedChannel(AsyncMock())
    channel.capabilities = Capabilities(False, False, False, False)
    channel.name = 'synthetic'
    work = channel._work = SenderWork()
    ack_entered, ack_return = asyncio.Event(), asyncio.Event()

    async def acknowledge():
        ack_entered.set()  # The native server could already have committed this ack.
        await ack_return.wait()

    item = SimpleNamespace(user='same', conversation='room', group=None)
    now = channel._clock()
    delivery = EventDelivery('synthetic', now, False, item, acknowledge)
    admitting = asyncio.create_task(channel._deliver(delivery, now-1, {}, work))
    await ack_entered.wait()
    assert work.empty.is_set()
    await channel.quiesce()
    drained = asyncio.create_task(channel.drain())
    await asyncio.sleep(0)
    assert not drained.done()
    ack_return.set()
    await admitting
    assert work.size == 1
    await asyncio.sleep(0)
    assert not drained.done()
    assert await work.next() is item
    work.finish(item)
    await asyncio.wait_for(drained, 1)


@pytest.mark.asyncio
async def test_cleanup_does_not_start_resume_waiting_on_previous_turn():
    agent = Agent(None, object(), object())
    previous_entered = asyncio.Event()
    resumed = []

    async def previous(turn):
        previous_entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0)

    async def resume(turn):
        resumed.append(turn)

    agent._spawn('same', previous)
    await previous_entered.wait()
    agent._spawn('same', resume)
    await asyncio.sleep(0)
    await agent.cleanup()
    assert resumed == []
