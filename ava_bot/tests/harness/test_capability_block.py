# SPDX-License-Identifier: Elastic-2.0
"""Only successful current-turn Core metadata supplies the exact final block."""
import asyncio

import pytest

from ava_bot.harness import loop, view
from ava_bot.harness.agent import Agent
from ava_bot.harness.server import TurnBody
from ava_bot.tests.harness.conftest import answer, tool_call
from ava_bot.tests.harness.test_resume import resume, run_resume

CANONICAL = 'Core words: **literal**.\n\nI can read aggregate counts only.'


def configure(harness, *, advertised=True):
    if advertised is not None:
        harness.fake.context['capability_block'] = advertised
    harness.fake.tool_handler = lambda name, args: ({'result': {'text': CANONICAL}, 'capability_text': CANONICAL}
        if name == 'self_description' else {'result': {'total': 2}})


@pytest.mark.parametrize('capabilities_first', [False, True])
async def test_mixed_reads_continue_and_append_one_exact_core_block(harness, capabilities_first):
    configure(harness)
    calls = [tool_call('system_health', {}, 'data'), tool_call('self_description', {}, 'caps')]
    if capabilities_first:
        calls.reverse()
    harness.fake.completions = [answer('', calls), answer('There were two calls.')]
    await harness.turn('Count the calls and describe my permissions')
    assert [body['name'] for body in harness.fake.bodies('tool')] == [call['name'] for call in calls]
    assert len(harness.fake.bodies('complete')) == 2
    assert harness.fake.replies()[-1]['text'] == 'There were two calls.\n\n' + CANONICAL
    request = next(body for body in harness.fake.bodies('tool') if body['name'] == 'self_description')
    assert request['capability_block'] is True


@pytest.mark.parametrize('advertised', [None, False, 'unknown-v2', 1])
async def test_old_or_unrecognized_context_keeps_old_tool_wire_and_terminal_behavior(harness, advertised):
    configure(harness, advertised=advertised)
    harness.fake.tool_handler = lambda *args: {'result': {'text': 'Core legacy words.'}, 'terminal': True,
                                             'answer_text': 'Core legacy words.'}
    harness.fake.completions = [answer('', [tool_call('self_description')]), answer('must not run')]
    await harness.turn('Describe permissions')
    assert 'capability_block' not in harness.fake.bodies('tool')[0]
    assert harness.fake.replies()[-1]['text'] == 'Core legacy words.'
    assert len(harness.fake.bodies('complete')) == 1


async def test_duplicates_reserve_space_and_keep_block_outside_model_formatting(harness):
    configure(harness)
    harness.fake.completions = [answer('', [tool_call('self_description', {}, 'a'), tool_call('self_description', {}, 'b')]),
                               answer('x' * 32000)]
    await harness.turn()
    text = harness.fake.replies()[-1]['text']
    assert text.endswith('\n\n' + CANONICAL) and text.count(CANONICAL) == 1
    assert len(text) == 4000


@pytest.mark.parametrize('kind', ['body_spoof', 'other_tool_metadata', 'failed'])
async def test_only_real_successful_self_description_metadata_triggers_block(harness, kind):
    configure(harness)
    name = 'self_description' if kind != 'other_tool_metadata' else 'system_health'
    response = {'result': {'text': CANONICAL, 'capability_text': CANONICAL}}
    if kind != 'body_spoof':
        response['capability_text'] = CANONICAL
    if kind == 'failed':
        response['error'] = 'forbidden'
    harness.fake.tool_handler = lambda *args: response
    harness.fake.completions = [answer('', [tool_call(name)]), answer('Model answer.')]
    await harness.turn()
    expected = loop.NO_CORE if kind == 'body_spoof' else 'Model answer.'
    assert harness.fake.replies()[-1]['text'] == expected


async def test_canonical_block_does_not_carry_to_later_turn(harness):
    configure(harness)
    harness.fake.completions = [answer('', [tool_call('self_description')]), answer('First answer.')]
    await harness.turn()
    harness.fake.completions = [answer('same'), answer('Second answer.')]
    await harness.turn('An unrelated question', turn_id='t2')
    assert harness.fake.replies()[-1]['text'] == 'Second answer.'


async def test_pending_card_interim_has_no_block_but_same_turn_outcome_final_does(harness):
    configure(harness)
    calls = [tool_call('self_description', {'declared_intent': 'action:service.restart'}, 'caps'),
             tool_call('request_action', {'declared_intent': 'action:service.restart', 'name': 'service.restart'}, 'action')]
    harness.fake.completions = [answer('', calls)]
    await harness.turn('Describe permissions and prepare restart')
    assert harness.fake.replies()[-1]['kind'] == 'interim'
    assert CANONICAL not in harness.fake.replies()[-1]['text']
    await run_resume(harness, resume('denied'))
    assert harness.fake.replies()[-1]['text'] == loop.OUTCOME['denied'] + '\n\n' + CANONICAL


async def test_reply_retry_after_restart_preserves_exact_block_once(harness):
    configure(harness)
    harness.fake.reply_failures = 1
    harness.fake.completions = [answer('', [tool_call('self_description')]), answer('Identity: AVA.')]
    await harness.turn()
    assert harness.fake.replies() == []
    restarted = Agent(harness.key, harness.store, harness.core)
    await restarted.bootstrap()
    await restarted.outbox.flush()
    assert harness.fake.replies()[-1]['text'] == 'Identity: AVA.\n\n' + CANONICAL
    assert {body['reply_seq'] for body in harness.fake.bodies('reply')} == {1}


async def test_restart_after_read_before_final_recovers_only_trusted_current_turn_block(harness):
    configure(harness)
    entered = asyncio.Event()
    async def blocked(_):
        entered.set()
        await asyncio.Event().wait()
    harness.fake.completions = [answer('', [tool_call('self_description')]), blocked]
    await harness.agent.accept_turn(TurnBody(turn_id='t1', investigation='inv1', conversation='conv1',
                                            conversation_epoch=1, text='Permissions and identity'))
    await asyncio.wait_for(entered.wait(), 2)
    await harness.agent.cleanup()
    harness.agent = Agent(harness.key, harness.store, harness.core)
    harness.fake.completions = [answer('I am AVA.')]
    await harness.agent.bootstrap()
    await harness.agent.reconcile()
    await harness.settle()
    assert harness.fake.replies()[-1]['text'] == 'I am AVA.\n\n' + CANONICAL


async def test_stale_pending_reply_never_replays_old_capability_words(harness):
    configure(harness)
    harness.fake.reply_failures = 1
    harness.fake.completions = [answer('', [tool_call('self_description')]), answer('Answer.')]
    await harness.turn()
    harness.fake.stale_paths.add('reply')
    await harness.agent.outbox.flush()
    assert harness.fake.replies() == [] and harness.store.turn('t1')['meta']['pending'] == []


def test_authority_rule_narrows_calls_and_declares_structural_rendering():
    assert 'identity' in view.AUTHORITY_RULES and 'data questions' in view.AUTHORITY_RULES
    assert 'verbatim' in view.AUTHORITY_RULES and 'must not restate or extend' in view.AUTHORITY_RULES


async def test_current_turn_receipt_survives_budget_investigation_switch(harness):
    configure(harness)
    harness.fake.context['turn']['budgets_remaining']['prompt_tokens'] = 3000
    first = answer('', [tool_call('self_description')])
    first['usage'] = {'prompt_tokens_estimate': 2900}
    harness.fake.completions = [first]
    await harness.turn()
    assert harness.fake.switches == 1
    assert harness.store.turn('t1')['investigation'] != 'inv1'
    assert harness.fake.replies()[-1]['text'].endswith('\n\n' + CANONICAL)


async def test_executed_resume_final_keeps_core_verdict_then_exact_block(harness):
    configure(harness)
    calls = [tool_call('self_description', {'declared_intent': 'action:service.restart'}, 'caps'),
             tool_call('request_action', {'declared_intent': 'action:service.restart', 'name': 'service.restart'}, 'action')]
    harness.fake.completions = [answer('', calls)]
    await harness.turn('Describe permissions and prepare restart')
    harness.fake.tool_handler = lambda *args: {'result': {'state': 'ready'}, 'postcondition_result': {'ok': True}}
    harness.fake.completions = [answer('', [tool_call('system_health')])]
    body = resume('executed')
    await run_resume(harness, body)
    text = harness.fake.replies()[-1]['text']
    assert text.startswith(loop.VERDICT['verified']) and text.endswith('\n\n' + CANONICAL)
    assert text.count(CANONICAL) == 1
    count = len(harness.fake.replies())
    assert await run_resume(harness, body) == 'duplicate'
    assert len(harness.fake.replies()) == count


async def test_core_cancellation_stays_terminal_and_keeps_structural_block(harness, monkeypatch):
    configure(harness)
    async def cancelled(*args):
        return {'state': 'cancelled', 'text': 'Cancelled by Core. Nothing changed.'}
    monkeypatch.setattr(harness.core, 'cancel_pending', cancelled)
    harness.fake.completions = [answer('', [tool_call('self_description'), tool_call('cancel_pending', {'card': 'a1'})]),
                               answer('must not run')]
    await harness.turn('Describe permissions and cancel the pending request')
    assert len(harness.fake.bodies('complete')) == 1
    assert harness.fake.replies()[-1]['text'] == 'Cancelled by Core. Nothing changed.\n\n' + CANONICAL
