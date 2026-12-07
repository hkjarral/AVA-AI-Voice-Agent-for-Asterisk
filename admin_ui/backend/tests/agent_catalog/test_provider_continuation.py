"""Provider roster continuation uses complete records and current policy."""
import copy
from types import SimpleNamespace

import pytest

from assistant.dispatcher import ToolError, call_tool, _size
from assistant.tools import catalog as tools
from .conftest import ADMIN, VIEWER

RESOURCES = ('providers.health', 'providers.meta', 'providers.cost_estimate')


@pytest.fixture
def roster(site, monkeypatch):
    from api import calls, config
    data = {
        'providers.health': [SimpleNamespace(provider_name=f'provider-{i}', outcome='completed') for i in range(9)],
        'providers.meta': {'providers': [dict(name=f'provider-{i}', kind='grok', is_full_agent=True, enabled=True,
            voice_mode='freeform', voices=[{'id': 'voice', 'name': '多"\\' * 12}], default_voice='voice',
            agent_language=None, tts_version=None) for i in range(9)]},
        'providers.cost_estimate': dict(rate_table_date=None, currency='USD', total_estimate=None,
            providers=[dict(provider=f'provider-{i}', unit='minute', rate=None, rate_source=None,
                total=None, status='no_rate') for i in range(9)])}
    async def records(**kw):
        return copy.deepcopy(data['providers.health'])[kw['offset']:kw['offset']+kw['limit']]
    async def meta():
        return copy.deepcopy(data['providers.meta'])
    monkeypatch.setattr(site, 'list', records)
    monkeypatch.setattr(config, 'get_providers_voice_meta', meta)
    monkeypatch.setattr(calls, '_cost_estimate', lambda tab: copy.deepcopy(data['providers.cost_estimate']))
    return data


async def read(resource, params=None, actor=ADMIN):
    return await call_tool(actor, 'ava_read', {'resource': resource, 'params': params or {}})


@pytest.mark.asyncio
@pytest.mark.parametrize('resource', RESOURCES)
@pytest.mark.parametrize('pressure', [False, True])
async def test_roster_pages_keep_full_records_and_global_context(roster, monkeypatch, resource, pressure):
    baseline = (await read(resource))['data']
    if pressure:
        monkeypatch.setattr(tools, '_DATA_BYTES', 850)
    rows = {} if resource.endswith('health') else []
    params = {'limit': 3}
    for _ in range(20):
        result = await read(resource, params)
        data = result['data']
        if isinstance(rows, dict): rows.update(data['providers'])
        else: rows.extend(data['providers'])
        assert {k:v for k,v in data.items() if k not in ('providers', 'page_info')} == {
            k:v for k,v in baseline.items() if k != 'providers'}
        assert data['page_info']['total'] == 9
        assert data['page_info']['returned'] == len(data['providers'])
        if pressure: assert _size(result) <= 850
        if result['next_cursor'] is None: break
        params['cursor'] = result['next_cursor']
    else: pytest.fail('Continuation never finished')
    assert rows == baseline['providers']


@pytest.mark.asyncio
@pytest.mark.parametrize('resource', RESOURCES)
@pytest.mark.parametrize('mutation', ['insert', 'delete', 'replace', 'reorder'])
async def test_changed_roster_requires_restart(roster, resource, mutation):
    first = await read(resource, {'limit': 2})
    rows = roster[resource] if resource.endswith('health') else roster[resource]['providers']
    if mutation == 'insert': rows.insert(0, copy.deepcopy(rows[0]))
    if mutation == 'delete': rows.pop()
    if mutation == 'replace':
        if resource.endswith('health'): rows[-1].provider_name = 'replacement'
        else: rows[-1]['name' if resource.endswith('meta') else 'provider'] = 'replacement'
    if mutation == 'reorder': rows.reverse()
    with pytest.raises(ToolError, match='bad_args') as exc:
        await read(resource, {'limit': 2, 'cursor': first['next_cursor']})
    assert 'Restart' in exc.value.valid_arguments['hint']
    assert 'cursor' not in exc.value.valid_arguments['params']


@pytest.mark.asyncio
@pytest.mark.parametrize('resource', RESOURCES)
async def test_bad_field_limit_resource_and_cursor_fail_closed(roster, resource):
    first = await read(resource, {'limit': 2})
    for params in ({'field': 'voices'}, {'limit': 51}, {'cursor': 'providers:a:aaaaaaaaaaaaaaaaaaaaaaaa'},
                   {'limit': 3, 'cursor': first['next_cursor']}):
        with pytest.raises(ToolError, match='bad_args'):
            await read(resource, params)
    other = next(name for name in RESOURCES if name != resource)
    with pytest.raises(ToolError, match='bad_args'):
        await read(other, {'limit': 2, 'cursor': first['next_cursor']})


@pytest.mark.asyncio
@pytest.mark.parametrize('resource', RESOURCES)
async def test_small_response_shape_and_explicit_selection(roster, resource):
    result = await read(resource)
    assert 'page_info' not in result['data'] and result['next_cursor'] is None
    assert result['truncated'] is False
    selected = await read(resource, {'field': 'providers', 'limit': 2})
    assert selected['data']['page_info']['field'] == 'providers'
    assert selected['data']['page_info']['start'] == 0
    assert len(selected['data']['providers']) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize('resource', RESOURCES)
async def test_smallest_complete_row_fits_or_fails_without_consumption(roster, monkeypatch, resource):
    first = await read(resource, {'field': 'providers', 'limit': 1})
    monkeypatch.setattr(tools, '_DATA_BYTES', _size(first))
    fitted = await read(resource, {'field': 'providers', 'limit': 3})
    assert fitted['data']['providers'] == first['data']['providers']
    assert fitted['data']['page_info']['returned'] == 1
    assert fitted['next_cursor'] is not None
    monkeypatch.setattr(tools, '_DATA_BYTES', 1)
    with pytest.raises(ToolError, match='too_large'):
        await read(resource, {'field': 'providers', 'limit': 3})


@pytest.mark.asyncio
@pytest.mark.parametrize('resource', RESOURCES)
async def test_giant_single_field_remains_explicit_open_failure(roster, resource):
    rows = roster[resource] if resource.endswith('health') else roster[resource]['providers']
    if resource.endswith('health'): rows[0].provider_name = '大' * 25000
    else: rows[0]['name' if resource.endswith('meta') else 'provider'] = '大' * 25000
    with pytest.raises(ToolError, match='too_large'):
        await read(resource, {'field': 'providers', 'limit': 1})


@pytest.mark.asyncio
@pytest.mark.parametrize('resource', RESOURCES)
async def test_viewer_projection_and_fresh_direct_authority(roster, monkeypatch, resource):
    from dataclasses import replace
    from services import chat_authority
    rows = roster[resource] if resource.endswith('health') else roster[resource]['providers']
    if resource.endswith('health'): rows[0].provider_name = 'private provider prose'
    else: rows[0]['name' if resource.endswith('meta') else 'provider'] = 'private provider prose'
    actor = chat_authority.ChatPrincipal('service', 'gateway', 'gateway', frozenset({'calls.read', 'config.read'}),
        False, VIEWER, channel='telegram', external_id='fixture', audience='direct')
    current = [actor]
    monkeypatch.setattr(chat_authority, 'current', lambda principal: principal == current[0])
    first = await read(resource, {'limit': 2}, actor)
    assert 'private provider prose' not in str(first)
    params = {'limit': 2, 'cursor': first['next_cursor']}
    assert (await read(resource, params, actor))['data']['page_info']['start'] == 2
    current[0] = replace(actor, capabilities=frozenset({'calls.read'}))
    with pytest.raises(ToolError, match='forbidden'):
        await read(resource, params, actor)
    for audience in ('counts', 'call_content'):
        group = replace(actor, audience=audience, group_id='fixture-group')
        current[0] = group
        with pytest.raises(ToolError, match='forbidden'):
            await read(resource, params, group)
    with pytest.raises(ToolError, match='bad_args'):
        await read(resource, params, ADMIN)


@pytest.mark.asyncio
async def test_cost_tab_and_unavailable_configuration_do_not_reuse_cursor(roster):
    first = await read('providers.cost_estimate', {'tab': 'full', 'limit': 2})
    with pytest.raises(ToolError, match='bad_args'):
        await read('providers.cost_estimate', {'tab': 'modular', 'limit': 2, 'cursor': first['next_cursor']})
    roster['providers.cost_estimate']['providers'] = None
    unavailable = await read('providers.cost_estimate')
    assert 'providers' not in unavailable['data'] and unavailable['next_cursor'] is None
    with pytest.raises(ToolError, match='bad_args'):
        await read('providers.cost_estimate', {'limit': 2, 'cursor': first['next_cursor']})
