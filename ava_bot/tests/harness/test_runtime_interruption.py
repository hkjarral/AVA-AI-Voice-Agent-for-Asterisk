# SPDX-License-Identifier: Elastic-2.0
"""A retiring runtime preserves work; Core authority controls its next generation."""
import asyncio

import pytest

from ava_bot.harness.agent import Agent
from ava_bot.harness.server import TurnBody
from ava_bot.tests.harness.conftest import answer


async def blocked_turn(harness):
    entered = asyncio.Event()

    async def blocked(body):
        entered.set()
        await asyncio.Event().wait()

    harness.fake.completions = [blocked]
    await harness.agent.accept_turn(TurnBody(turn_id='t1', investigation='inv1',
        conversation='conv1', conversation_epoch=1, text='synthetic recovery request'))
    await asyncio.wait_for(entered.wait(), 2)
    harness.fake.reply_failures = 1
    await harness.agent.outbox.send(harness.store.turn('t1'), 'interim', 'synthetic held reply', [], state='running')
    assert harness.store.turn('t1')['meta']['pending']


async def next_generation(harness):
    harness.agent = Agent(harness.key, harness.store, harness.core)
    await harness.agent.bootstrap()
    return harness.agent


@pytest.mark.parametrize('core_state', ['running', 'failed', 'revoked', 'unknown'])
async def test_cleanup_preserves_running_work_then_reconciles_core_authority(harness, core_state):
    await blocked_turn(harness)
    old = harness.agent
    before = harness.store.turn('t1')
    await old.cleanup()
    assert all(task.done() for task in old.owned_tasks)
    after = harness.store.turn('t1')
    assert after['state'] == 'running'
    assert after['meta']['pending'] == before['meta']['pending']
    assert not any(e['payload'].get('code') == 'cancelled' for e in harness.events())
    harness.fake.core_states['t1'] = core_state
    harness.fake.completions = [answer('synthetic resumed result')]
    agent = await next_generation(harness)
    await agent.reconcile()
    await harness.settle()
    if core_state == 'running':
        assert harness.store.turn('t1')['state'] == 'finished'
        assert harness.fake.replies()[-1]['text'] == 'synthetic resumed result'
    else:
        assert harness.store.turn('t1')['state'] == ('failed' if core_state == 'unknown' else core_state)
        assert harness.store.turn('t1')['meta']['pending'] == []
        assert harness.fake.replies() == []


@pytest.mark.parametrize('when', ['before', 'during', 'after'])
async def test_authoritative_cancel_wins_over_runtime_cleanup(harness, when):
    await blocked_turn(harness)
    if when == 'before':
        await harness.agent.cancel('t1', 'synthetic Core cancellation')
        await harness.agent.cleanup()
    elif when == 'during':
        await asyncio.gather(harness.agent.cleanup(), harness.agent.cancel('t1', 'synthetic Core cancellation'))
    else:
        await harness.agent.cleanup()
        await harness.agent.cancel('t1', 'synthetic Core cancellation')
    assert harness.store.turn('t1')['state'] == 'cancelled'
    assert harness.store.turn('t1')['meta']['pending'] == []
    assert harness.fake.replies() == []


async def test_new_generation_does_not_inherit_interruption_suppression(harness):
    await blocked_turn(harness)
    await harness.agent.cleanup()
    agent = await next_generation(harness)
    entered = asyncio.Event()

    async def blocked(body):
        entered.set()
        await asyncio.Event().wait()

    harness.fake.core_states['t1'] = 'running'
    harness.fake.completions = [blocked]
    await agent.reconcile()
    await asyncio.wait_for(entered.wait(), 2)
    task = agent.tasks['t1']
    task.cancel()
    await harness.settle()
    assert harness.store.turn('t1')['state'] == 'cancelled'
    assert harness.store.turn('t1')['meta']['pending'] == []


@pytest.mark.parametrize('when', ['before', 'during', 'after'])
async def test_revoke_wins_over_runtime_cleanup(harness, when):
    await blocked_turn(harness)
    if when == 'before':
        await harness.agent.revoke(['inv1'], [])
        await harness.agent.cleanup()
    elif when == 'during':
        await asyncio.gather(harness.agent.cleanup(), harness.agent.revoke(['inv1'], []))
    else:
        await harness.agent.cleanup()
        await harness.agent.revoke(['inv1'], [])
    assert harness.store.turn('t1') is None
    assert harness.events() == []
    assert harness.fake.replies() == []


async def test_cleanup_preserves_inflight_resume_for_core_reconciled_restart(harness):
    from ava_bot.tests.harness.test_resume import awaiting, resume
    await awaiting(harness)
    entered = asyncio.Event()

    async def blocked(body):
        entered.set()
        await asyncio.Event().wait()

    harness.fake.completions = [blocked]
    body = resume()
    assert await harness.agent.accept_resume(body) == 'accepted'
    await asyncio.wait_for(entered.wait(), 2)
    before = harness.store.turn('t1')
    await harness.agent.cleanup()
    after = harness.store.turn('t1')
    assert after['state'] == 'running'
    assert after['meta']['resume'] == before['meta']['resume']
    harness.fake.core_states['t1'] = 'running'
    harness.fake.completions = [answer('synthetic restart verification')]
    agent = await next_generation(harness)
    await agent.reconcile()
    await harness.settle()
    assert harness.store.turn('t1')['state'] == 'finished'
    assert harness.fake.replies()[-1]['kind'] == 'final'
    assert len(harness.fake.bodies('action')) == 1
