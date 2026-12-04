# SPDX-License-Identifier: Elastic-2.0
"""A completed last-round answer is delivered within the existing ceilings."""
import pytest

from ava_bot.harness import budget, loop
from ava_bot.tests.harness.conftest import answer, tool_call


def prior_reads():
    return [answer('', [tool_call('system_health', {'sample':i}, f'read{i}')]) for i in range(5)]


def assert_boundary(harness):
    completions = harness.fake.bodies('complete')
    assert len(completions) == budget.TURN_ROUNDS == 6
    assert completions[-1]['tools'] == []
    assert loop.WRAP_UP in completions[-1]['messages'][0]['content']
    assert len(harness.fake.bodies('tool')) == 5
    assert not harness.fake.bodies('action')
    assert harness.store.turn('t1')['state'] == 'finished'


async def test_last_allowed_round_publishes_usable_answer_without_false_exhaustion(harness):
    harness.fake.completions = prior_reads() + [answer('Two calls completed and the AI engine is healthy.')]
    await harness.turn()
    assert_boundary(harness)
    assert harness.fake.replies()[-1]['text'] == 'Two calls completed and the AI engine is healthy.'
    assert not any(e['kind'] == 'budget' for e in harness.events())


@pytest.mark.parametrize('completion', [answer(''), answer('   '), {'error':'model_unavailable'},
    answer('Do not claim this is complete.', [tool_call('request_action', {'name':'service.restart', 'inputs':{'service':'admin_ui'}}, 'unauthorized')]),
    answer('', [tool_call('cancel_pending', {'card':'unoffered'}, 'unauthorized')])])
async def test_empty_failed_or_unoffered_last_round_remains_bounded_and_inert(harness, completion):
    harness.fake.completions = prior_reads() + [completion]
    await harness.turn()
    assert_boundary(harness)
    assert harness.fake.replies()[-1]['text'].endswith(loop.CONTINUE)
    assert any(e['kind'] == 'budget' for e in harness.events())
    assert not harness.fake.bodies('cancel_pending')


async def test_last_round_answer_still_rewrites_unverified_action_claim(harness):
    harness.fake.completions = prior_reads() + [answer('I restarted the AI engine.')]
    await harness.turn()
    assert_boundary(harness)
    text = harness.fake.replies()[-1]['text']
    assert 'I restarted' not in text
    assert 'all my steps' not in text
    assert any(e['kind'] == 'error' and e['payload']['code'] == 'unverified_claim' for e in harness.events())


async def test_last_round_answer_needs_no_previous_read_to_be_delivered(harness, monkeypatch):
    monkeypatch.setattr(budget, 'TURN_ROUNDS', 1)
    harness.fake.completions = [answer('AVA is your assistant.')]
    await harness.turn('Who are you?')
    assert len(harness.fake.bodies('complete')) == 1
    assert harness.fake.bodies('complete')[0]['tools'] == []
    assert harness.fake.replies()[-1]['text'] == 'AVA is your assistant.'
    assert not [e for e in harness.events() if e['kind'] == 'budget']
    assert not harness.fake.bodies('tool')
    assert not harness.fake.bodies('action')
