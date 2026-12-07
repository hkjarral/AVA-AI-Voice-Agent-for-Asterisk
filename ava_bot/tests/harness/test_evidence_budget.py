# SPDX-License-Identifier: Elastic-2.0
"""Evidence-only regression checks; independent of first-turn intent selection."""
import json
from types import SimpleNamespace

import pytest

from ava_bot.harness import loop, view
from ava_bot.harness.budget import Budget
from ava_bot.harness.core_client import Envelope
from ava_bot.tests.harness.test_view import ev, pair


def test_full_current_and_earlier_inline_evidence():
    body = json.dumps({'facts': ['é"\\' * 300, 'middle-fact', 'tail']})
    events = [*pair(1, 'old', body), ev(4, 'user', {'text': 'more'}, turn='t2'), *pair(5, 'new', body)]
    results = [m['content'] for m in view.build({}, None, events) if m['role'] == 'tool']
    assert results == [body, body]


def test_live_blob_and_sensitive_evidence_survives_view_without_persisting_body():
    body = json.dumps({'fact': '多"\\' * 3000})
    events = [ev(1, 'tool_result_ref', {'blob_id': 'b', 'bytes': len(body.encode()), 'head': body[:300],
                                    'reread': {'name': 'get_call', 'arguments': {'call_id': 'invented'}}}),
              ev(2, 'tool_result', {'receipt': loop.SENSITIVE_RECEIPT,
                                    'reread': {'name': 'get_call', 'arguments': {'call_id': 'invented'}}})]
    live = view.build({}, None, events, overlay={1: body, 2: body})
    assert all(m['content'].endswith(body) for m in live[1:])
    restarted = view.build({}, None, events)
    assert all('get_call' in m['content'] and 'invented' in m['content'] for m in restarted[1:])
    assert body not in json.dumps(events)


def test_eight_result_batch_counts_json_escaping_schemas_and_envelope():
    messages = [{'role': 'tool', 'tool_call_id': str(i), 'content': '多"\\' * 500} for i in range(8)]
    offered = [{'type': 'function', 'function': {'name': 'x', 'description': 'schema' * 1000}}]
    envelope = {'turn_id': 't', 'investigation': 'i', 'conversation_epoch': 1, 'seq': 3}
    size = view.measure_request(messages, offered, envelope)
    raw = json.dumps({**envelope, 'messages': messages, 'tools': offered}, ensure_ascii=False,
                     separators=(',', ':')).encode()
    assert size['bytes'] == len(raw)
    assert size['tokens'] >= (len(raw) + 3) // 4
    assert view.needs_compaction(messages, {'context_tokens': 2000}, offered, envelope)
    assert view.needs_compaction(messages, {'context_tokens': 10**6}, offered * 20, envelope)


@pytest.mark.asyncio
async def test_complete_accounts_gateway_estimate_without_claiming_actual_usage():
    class Core:
        async def complete(self, *args):
            return {'content': 'ok', 'usage': {'prompt_tokens_estimate': 5432}}
    runner = object.__new__(loop.Runner)
    runner.core = Core()
    work = SimpleNamespace(env=Envelope('t', 'i', 1), context={}, budget=Budget())
    response = await runner._complete(work, [{'role': 'user', 'content': 'q'}], [])
    assert work.budget.remaining['prompt_tokens'] == 400000 - 5432
    assert 'prompt_tokens' not in response['usage']


@pytest.mark.asyncio
async def test_complete_never_sends_an_oversized_schema_or_message_batch():
    class Core:
        async def complete(self, *args):
            pytest.fail('Oversized request reached Core')
    runner = object.__new__(loop.Runner)
    runner.core = Core()
    work = SimpleNamespace(env=Envelope('t', 'i', 1), context={}, budget=Budget())
    for messages, offered in [([{'role': 'user', 'content': 'x'}] * 65, []),
                              ([{'role': 'user', 'content': 'q'}], [{'description': 'x' * 131072}])]:
        response = await runner._complete(work, messages, offered)
        assert response['error'] == 'context_overflow'
    assert work.budget.rounds_used == 0


def test_output_reserve_and_hard_message_ceiling():
    messages = [{"role": "user", "content": "q"}]
    tokens = view.measure_request(messages, [])['tokens']
    assert not view.fits_request(messages, [], {'context_tokens': tokens + 1199})
    assert view.fits_request(messages, [], {'context_tokens': tokens + 1200})
    assert view.fits_request(messages * 64, [], {'context_tokens': 1000000})
    assert not view.fits_request(messages * 65, [], {'context_tokens': 1000000})


@pytest.mark.asyncio
@pytest.mark.parametrize('sensitive', [False, True])
async def test_eight_results_reach_answering_model_with_middle_facts(harness, sensitive):
    from ava_bot.tests.harness.conftest import answer, tool_call
    # Isolate the evidence comparison from the separately measured blind first pass.
    harness.fake.context['turn']['declared_intent'] = 'read'
    facts = {str(i): {'text': '多"\\' * 400, 'middle_fact': 'invented-' + str(i),
                      'tail': 'é' * 300} for i in range(8)}
    harness.fake.tool_handler = lambda name, args: {'result': facts[args['n']], 'sensitive': sensitive}
    calls = [tool_call('system_health', {'n': str(i)}, 'c' + str(i)) for i in range(8)]
    harness.fake.completions = [answer('', calls), answer('Eight results checked.')]
    await harness.turn()
    request = harness.fake.bodies('complete')[1]
    results = [json.loads(m['content']) for m in request['messages'] if m['role'] == 'tool']
    assert results == list(facts.values())
    raw = json.dumps(request, ensure_ascii=False, separators=(',', ':')).encode()
    assert len(raw) <= 131072 and len(request['messages']) <= 64
    if sensitive:
        assert all('middle_fact' not in json.dumps(e) for e in harness.events())
    # A reconstructed view, including after process restart, has safe re-read receipts.
    restarted = view.build({}, None, harness.events())
    if sensitive:
        assert all('invented-' not in (m.get('content') or '') for m in restarted)
        assert all('system_health' in m['content'] for m in restarted if m['role'] == 'tool')


@pytest.mark.asyncio
@pytest.mark.parametrize('context_tokens', [32000, 24000])
async def test_full_latest_batch_above_soft_threshold_still_reaches_answering_model(harness, context_tokens):
    from ava_bot.tests.harness.conftest import answer, tool_call
    from ava_bot.tests.harness.test_view import SUMMARY_OK
    harness.fake.context['turn']['declared_intent'] = 'read'
    harness.fake.context['model']['context_tokens'] = context_tokens
    facts = {str(i): {'text': 'x' * 5990 + 'middle-fact-' + str(i) + 'x' * 5990} for i in range(8)}
    harness.fake.tool_handler = lambda name, args: {'result': facts[args['n']]}
    calls = [tool_call('system_health', {'n': str(i)}, 'c' + str(i)) for i in range(8)]
    # The user/history prefix may be condensed; the complete latest batch must stay intact.
    harness.fake.completions = [answer('', calls), answer(SUMMARY_OK), answer('Eight complete results checked.')]
    await harness.turn()
    requests = harness.fake.bodies('complete')
    answering = [request for request in requests if sum(m['role'] == 'tool' for m in request['messages']) == 8]
    if context_tokens == 24000:
        assert answering == []
        assert harness.fake.replies()[-1]['text'] == loop.NO_SUMMARY
        return
    assert len(answering) == 1
    request = answering[0]
    envelope = {key: request[key] for key in ('turn_id', 'investigation', 'conversation_epoch', 'seq')}
    assert view.needs_compaction(request['messages'], harness.fake.context['model'], request['tools'], envelope)
    assert view.fits_request(request['messages'], request['tools'], harness.fake.context['model'], envelope)
    assert [json.loads(m['content']) for m in request['messages'] if m['role'] == 'tool'] == list(facts.values())
    assert harness.fake.replies()[-1]['text'] == 'Eight complete results checked.'
    assert len([event for event in harness.events() if event['kind'] == 'condensation']) == 1
