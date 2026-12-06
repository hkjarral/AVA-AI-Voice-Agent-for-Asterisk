"""Named aggregate pages retain complete rows and global source facts."""
import copy

import pytest

from assistant.dispatcher import ToolError, call_tool
from assistant.tools import catalog as tools
from .conftest import ADMIN, VIEWER

RESOURCES = ('calls.stats', 'calls.by_agent', 'calls.by_provider', 'calls.latency')


@pytest.fixture
def aggregate_sources(site, monkeypatch):
    from services import call_history_summary as summary
    from api import calls
    data = {
        'calls.stats': {'total_calls': 123, 'providers': {f'provider-{i}-多"\\': i for i in range(9)},
                        'contexts': {'desk': 123}},
        'calls.by_agent': {'period': 'all', 'agents': [dict(agent=f'agent-{i}-多"\\', calls=i, transfers=0,
            abandoned=0, median_duration_s=None, median_latency_ms=None, measured_calls=0, issues=0) for i in range(9)],
            'totals': dict(calls=123, transfers=0, median_duration_s=None, median_latency_ms=None)},
        'calls.by_provider': {'period': 'all', 'full_agents': [dict(provider=f'provider-{i}-多"\\', calls=i,
            median_first_reply_ms=None, measured_calls=0, failed_calls=0, last_error=None) for i in range(9)],
            'modular': [dict(provider='modular', kind='llm', calls=1, median_stage_ms=None, measured_calls=0)],
            'stages': {'llm': 'Language model'}},
        'calls.latency': {'window_hours': 24, 'stacks': [dict(stack=f'stack-{i}-多"\\', samples=i,
            median_ms=1, p95_ms=2) for i in range(9)]}}
    async def stats(**kw):
        return copy.deepcopy(data['calls.stats'])
    async def latency(**kw):
        return copy.deepcopy(data['calls.latency']['stacks'])
    monkeypatch.setattr(site, 'get_stats', stats)
    monkeypatch.setattr(site, 'latency_by_stack', latency)
    monkeypatch.setattr(summary, 'by_agent', lambda *args: copy.deepcopy(data['calls.by_agent']))
    monkeypatch.setattr(summary, 'by_provider', lambda *args: copy.deepcopy(data['calls.by_provider']))
    monkeypatch.setattr(calls, '_agent_issue_rows', lambda: [])
    return data


async def read(resource, params=None, actor=ADMIN):
    return await call_tool(actor, 'ava_read', {'resource': resource, 'params': params or {}})


FIELDS = {'calls.stats': ('providers', 'contexts', 'outcomes', 'pipelines'),
          'calls.by_agent': ('agents',), 'calls.by_provider': ('full_agents', 'modular'),
          'calls.latency': ('stacks',)}


@pytest.mark.asyncio
@pytest.mark.parametrize('resource', RESOURCES)
@pytest.mark.parametrize('byte_pressure', [False, True])
async def test_all_aggregate_pages_preserve_rows_and_global_facts(aggregate_sources, monkeypatch, resource, byte_pressure):
    baseline = (await read(resource))['data']
    if byte_pressure:
        monkeypatch.setattr(tools, '_DATA_BYTES', 1000)
    params = {'limit': 3}
    found = {field: {} if isinstance(baseline[field], dict) else [] for field in FIELDS[resource]}
    for _ in range(40):
        result = await read(resource, params)
        data = result['data']
        for field in found:
            if isinstance(found[field], dict):
                found[field].update(data[field])
            else:
                found[field].extend(data[field])
        for key in set(baseline) - set(found):
            assert data[key] == baseline[key]
        info = data['page_info']
        assert info['total'] == len(baseline[info['field']])
        assert info['returned'] == len(data[info['field']])
        assert info['totals'] == {field: len(baseline[field]) for field in found}
        if byte_pressure:
            from assistant.dispatcher import _size
            assert _size(result) <= 1000
        if not result['next_cursor']:
            break
        params['cursor'] = result['next_cursor']
    else:
        pytest.fail('Nonterminating continuation')
    assert found == {field: baseline[field] for field in found}


@pytest.mark.asyncio
@pytest.mark.parametrize('resource', RESOURCES)
@pytest.mark.parametrize('change', ['insert', 'delete', 'replace', 'reorder'])
async def test_source_changes_require_explicit_restart(aggregate_sources, resource, change):
    field = FIELDS[resource][0]
    first = await read(resource, {'field': field, 'limit': 2})
    rows = aggregate_sources[resource][field]
    if isinstance(rows, dict):
        items = list(rows.items())
        if change == 'insert': items.append(('new-provider', 1))
        if change == 'delete': items.pop()
        if change == 'replace': items[-1] = ('replacement-provider', 1)
        if change == 'reorder': items.reverse()
        aggregate_sources[resource][field] = dict(items)
    else:
        if change == 'insert': rows.append(copy.deepcopy(rows[0]))
        if change == 'delete': rows.pop()
        if change == 'replace': rows[-1] = {**rows[-1], next(iter(rows[-1])): 'replacement'}
        if change == 'reorder': rows.reverse()
    with pytest.raises(ToolError, match='bad_args') as exc:
        await read(resource, {'field': field, 'limit': 2, 'cursor': first['next_cursor']})
    assert 'Restart' in exc.value.valid_arguments['hint']


@pytest.mark.asyncio
@pytest.mark.parametrize('resource', RESOURCES)
async def test_selection_params_and_resource_bind_cursor(aggregate_sources, resource):
    first = await read(resource, {'limit': 2})
    for params in ({'limit': 3, 'cursor': first['next_cursor']},
                   {'field': 'invalid', 'cursor': first['next_cursor']},
                   {'cursor': 'stacks:a:aaaaaaaaaaaaaaaaaaaaaaaa'}):
        with pytest.raises(ToolError, match='bad_args'):
            await read(resource, params)
    other = next(item for item in RESOURCES if item != resource)
    with pytest.raises(ToolError, match='bad_args'):
        await read(other, {'limit': 2, 'cursor': first['next_cursor']})


@pytest.mark.asyncio
@pytest.mark.parametrize('resource', RESOURCES)
async def test_continuations_recheck_group_audience_grants_and_projection(aggregate_sources, monkeypatch, resource):
    from dataclasses import replace
    from services import chat_authority
    from services.viewer_projection import display_id
    actor = chat_authority.ChatPrincipal('service', 'gateway', 'gateway', frozenset({'calls.read'}), False, VIEWER,
        channel='telegram', external_id='fixture', group_id='fixture-group', audience='call_content')
    current = [actor]
    monkeypatch.setattr(chat_authority, 'current', lambda principal: principal == current[0])
    field = FIELDS[resource][0]
    if resource == 'calls.stats':
        aggregate_sources[resource][field] = {'unsafe label': 1, **{f'provider-{i}': i for i in range(8)}}
    first = await read(resource, {'field': field, 'limit': 2}, actor)
    collection = first['data'][field]
    label = next(iter(collection)) if isinstance(collection, dict) else collection[0][
        {'calls.by_agent': 'agent', 'calls.by_provider': 'provider', 'calls.latency': 'stack'}[resource]]
    original = next(iter(aggregate_sources[resource][field]))
    if isinstance(original, dict):
        original = original[{'calls.by_agent': 'agent', 'calls.by_provider': 'provider', 'calls.latency': 'stack'}[resource]]
    assert label == display_id(original)
    params = {'field': field, 'limit': 2, 'cursor': first['next_cursor']}
    assert (await read(resource, params, actor))['data']['page_info']['start'] == 2
    current[0] = replace(actor, capabilities=frozenset())
    with pytest.raises(ToolError, match='forbidden'):
        await read(resource, params, actor)
    actor = replace(actor, audience='counts')
    current[0] = actor
    with pytest.raises(ToolError, match='forbidden'):
        await read(resource, params, actor)
    # An administrator's cursor is not reusable against a different authorized projection.
    with pytest.raises(ToolError, match='bad_args'):
        await read(resource, params, ADMIN)


@pytest.mark.asyncio
@pytest.mark.parametrize('resource', ['calls.stats', 'calls.by_agent', 'calls.by_provider'])
async def test_paged_aggregate_content_filters_keep_existing_grant_requirement(aggregate_sources, resource):
    with pytest.raises(ToolError, match='forbidden'):
        await read(resource, {'caller_name': 'Fixture Caller', 'limit': 2}, VIEWER)


@pytest.mark.asyncio
async def test_provider_error_rows_remain_redacted_across_pages(aggregate_sources):
    from .conftest import SECRET, NUMBERS
    for row in aggregate_sources['calls.by_provider']['full_agents']:
        row['last_error'] = f'caller {NUMBERS[0]} key {SECRET}'
    cursor = None
    for _ in range(6):
        result = await read('calls.by_provider', {'field': 'full_agents', 'limit': 2, 'cursor': cursor}, VIEWER)
        assert SECRET not in str(result) and NUMBERS[0] not in str(result)
        assert all(row['last_error'] for row in result['data']['full_agents'])
        cursor = result['next_cursor']
        if not cursor:
            break
    assert cursor is None


@pytest.mark.asyncio
@pytest.mark.parametrize('resource', RESOURCES)
async def test_small_aggregate_retains_original_shape(aggregate_sources, resource):
    result = await read(resource)
    assert 'page_info' not in result['data']
    assert result['next_cursor'] is None and result['truncated'] is False


@pytest.mark.asyncio
@pytest.mark.parametrize('resource', RESOURCES)
async def test_changed_source_filters_cannot_reuse_continuation(aggregate_sources, resource):
    first = await read(resource, {'limit': 2})
    params = {'limit': 2, 'cursor': first['next_cursor']}
    params.update({'hours': 12} if resource == 'calls.latency' else {'provider_name': 'different-provider'})
    with pytest.raises(ToolError, match='bad_args') as exc:
        await read(resource, params)
    assert 'cursor' not in exc.value.valid_arguments['params']


@pytest.mark.asyncio
@pytest.mark.parametrize('resource', RESOURCES)
async def test_single_oversized_aggregate_item_is_explicit_unresolved_failure(aggregate_sources, resource):
    field = FIELDS[resource][0]
    collection = aggregate_sources[resource][field]
    if isinstance(collection, dict):
        aggregate_sources[resource][field] = {'大' * 25000: 1}
    else:
        key = {'calls.by_agent': 'agent', 'calls.by_provider': 'provider', 'calls.latency': 'stack'}[resource]
        collection[0][key] = '大' * 25000
    with pytest.raises(ToolError, match='too_large'):
        await read(resource, {'field': field, 'limit': 1})


@pytest.mark.asyncio
async def test_valid_but_different_field_cannot_reuse_provider_cursor(aggregate_sources):
    first = await read('calls.by_provider', {'field': 'full_agents', 'limit': 2})
    with pytest.raises(ToolError, match='bad_args'):
        await read('calls.by_provider', {'field': 'modular', 'limit': 2, 'cursor': first['next_cursor']})
