"""No-network parity with the production engine's validated provider request."""
import pytest
from . import adapter


@pytest.mark.asyncio
async def test_multiround_provider_wire_consumes_production_normalization(monkeypatch):
    from src.core.assistant_model import _validate
    sent = []
    class Capture:
        async def complete(self, wire, **kwargs):
            sent.append((wire, kwargs))
            return {'message': {'content':'Two calls.'}, 'metrics':{}}
    monkeypatch.setattr(adapter, '_transport', Capture())
    monkeypatch.setenv('AVA_BASELINE_RUN_ID', 'synthetic-parity')
    tools = [{'type':'function', 'function':{'name':'query_calls','parameters':{'type':'object','properties':{}}}}]
    first = {'messages':[{'role':'user','content':'How many calls?'}], 'tools':tools, 'max_tokens':713}
    second = {'messages':first['messages'] + [
        {'role':'assistant','content':'','tool_calls':[{'id':'count1','name':'query_calls','arguments':{'period':'today'}}]},
        {'role':'tool','tool_call_id':'count1','content':'{"total":2}'}], 'tools':tools, 'max_tokens':389}
    for wire in (first, second):
        expected = _validate(wire)
        await adapter.complete(wire, scenario='count', trial=1)
        actual, options = sent[-1]
        assert actual['messages'] == expected['messages']
        assert actual['tools'] == list(expected.schemas.values())
        assert options['max_completion_tokens'] == expected.limit
        assert actual['reasoning_effort'] == 'none'
    normalized = sent[-1][0]['messages'][1]['tool_calls'][0]
    assert normalized['function']['arguments'] == '{"period": "today"}'
    assert normalized['function']['name'] == 'query_calls'
    assert normalized['type'] == 'function'
