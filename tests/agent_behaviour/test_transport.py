import asyncio
from decimal import Decimal
import pytest
from .budget import BudgetLedger, BudgetError
from .transport import OpenAITransport, Pricing, TransportError


def test_success_and_tools(tmp_path):
    ledger = BudgetLedger(tmp_path / 'l')
    async def sender(payload, key):
        assert payload['tools'][0]['type'] == 'function'
        return {'model': 'reported', 'choices': [{'message': {'content': 'ok'}}],
                'usage': {'prompt_tokens': 10, 'completion_tokens': 5,
                          'completion_tokens_details': {'reasoning_tokens': 3}}}
    transport = OpenAITransport(ledger, Pricing('explicit', '1', '2'), api_key='fake', sender=sender)
    wire = {'messages': [{'role': 'user', 'content': 'synthetic'}], 'tools': [{'type': 'function', 'function': {'name': 'fake_tool'}}]}
    result = asyncio.run(transport.complete(wire, attempt_id='a', run_id='r', max_completion_tokens=20))
    assert result['metrics']['reported_model'] == 'reported'
    assert ledger.total() == Decimal('.00002')
    with pytest.raises(BudgetError):
        asyncio.run(transport.complete(wire, attempt_id='a', run_id='r', max_completion_tokens=20))


@pytest.mark.parametrize('failure', ['timeout', 'error', 'missing_usage'])
def test_unknown_keeps_reservation(tmp_path, failure):
    ledger = BudgetLedger(tmp_path / 'l')
    calls = []
    async def sender(payload, key):
        calls.append(1)
        if failure == 'timeout':
            await asyncio.sleep(1)
        if failure == 'error':
            raise ValueError('SECRET')
        return {'choices': [{'message': {'content': 'ok'}}]}
    t = OpenAITransport(ledger, Pricing('x', '1', '2'), api_key='fake', sender=sender, timeout=.01)
    async def run():
        return await t.complete({'messages': []}, attempt_id='a', run_id='r', max_completion_tokens=20)
    if failure == 'missing_usage':
        assert asyncio.run(run())['metrics']['accounting'] == 'reserved_unknown'
    else:
        with pytest.raises(TransportError, match='reservation retained'):
            asyncio.run(run())
    assert len(calls) == 1
    assert ledger.total() > 0
    assert BudgetLedger(tmp_path / 'l').total() == ledger.total()


def test_cancel_retains_and_explicit_retry_reserves_again(tmp_path):
    ledger = BudgetLedger(tmp_path / 'l')
    started = asyncio.Event()
    async def sender(payload, key):
        started.set()
        await asyncio.sleep(100)
    t = OpenAITransport(ledger, Pricing('x', '1', '2'), api_key='fake', sender=sender)
    async def run():
        task = asyncio.create_task(t.complete({'messages': []}, attempt_id='a', run_id='r', max_completion_tokens=20))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(run())
    first = ledger.total()
    async def failed(payload, key):
        raise OSError()
    t._sender = failed
    with pytest.raises(TransportError):
        asyncio.run(t.complete({'messages': []}, attempt_id='retry-1', run_id='r', max_completion_tokens=20))
    assert ledger.total() == first * 2


def test_invalid_input_does_not_reserve_or_dispatch(tmp_path):
    ledger = BudgetLedger(tmp_path / 'l')
    async def sender(payload, key):
        pytest.fail('must not dispatch')
    t = OpenAITransport(ledger, Pricing('x', '1', '2'), api_key='fake', sender=sender)
    with pytest.raises(TransportError):
        asyncio.run(t.complete({'messages': [{'content': [{'image_url': 'https://x'}]}]},
                              attempt_id='a', run_id='r', max_completion_tokens=20))
    assert ledger.total() == 0


def test_reasoning_and_normalized_tools(tmp_path):
    ledger = BudgetLedger(tmp_path / 'l')
    async def sender(payload, key):
        assert payload['reasoning_effort'] == 'none'
        assert payload['service_tier'] == 'default'
        return {'choices': [{'message': {'content': None, 'tool_calls': [
            {'id': 'call_abc', 'type': 'function', 'function': {'name': 'end_call', 'arguments': '{}'}}]}}]}
    t = OpenAITransport(ledger, Pricing('x', '1', '2'), api_key='secret', sender=sender)
    wire = {'messages': [], 'tools': [{'type': 'function', 'function': {'name': 'end_call'}}],
            'reasoning_effort': 'none'}
    reply = asyncio.run(t.complete(wire, attempt_id='a', run_id='r', max_completion_tokens=20))
    assert reply['message']['tool_calls'] == [{'id': 'call_abc', 'name': 'end_call', 'arguments': {}}]


@pytest.mark.parametrize('response', [None, [], {'choices': []}, {'choices': [{'message': {'content': 'secret'}}]}])
def test_malformed_response_has_sanitized_attempt_metrics(tmp_path, response):
    ledger = BudgetLedger(tmp_path / 'l')
    async def sender(payload, key):
        return response
    t = OpenAITransport(ledger, Pricing('x', '1', '2'), api_key='secret', sender=sender)
    with pytest.raises(TransportError) as exc:
        asyncio.run(t.complete({'messages': []}, attempt_id='a', run_id='r', max_completion_tokens=20))
    assert exc.value.attempt_id == 'a'
    assert exc.value.metrics['reserved_usd'] == str(ledger.total())
    assert 'secret' not in str(exc.value)
