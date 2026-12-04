"""Home reads are complete operational projections or explicit unavailable evidence."""
import copy

import pytest

from assistant.dispatcher import ToolError, call_tool, _size
from assistant.tools import catalog as tools
from .conftest import ADMIN


async def read(resource, params=None, actor=ADMIN):
    return await call_tool(actor, 'ava_read', {'resource': resource, 'params': params or {}})


@pytest.mark.asyncio
async def test_fixed_overview_is_atomic_under_byte_pressure(site, monkeypatch):
    baseline = await read('home.overview')
    assert baseline['data']['window']['hours'] == 24
    monkeypatch.setattr(tools, '_DATA_BYTES', 400)
    with pytest.raises(ToolError, match='too_large') as exc:
        await read('home.overview')
    assert exc.value.valid_arguments == {'resource': 'home.overview',
        'hint': 'Complete overview exceeds the reply limit. Open Home in Admin.', 'admin_location': '/'}


@pytest.fixture
def home_rows(site, monkeypatch):
    from services import alerts, home_health
    data = {'alerts': [dict(id=f'alert-{i}', kind='fixture', subject='subject', severity='warning',
            summary='多"\\' * 10 + str(i), detail=None, state='open', href='/') for i in range(9)],
            'agents': [dict(slug=f'agent-{i:02}', calls=5, failed=1, unknown=0,
                            outcomes=['ok', 'ok', 'failed', 'ok', 'ok']) for i in range(12)]}
    async def alert_rows(*, state=None, limit=50, priority=False, **kw):
        return copy.deepcopy(data['alerts'][:1 if priority else limit])
    def health(*, after='', limit=None):
        rows = [row for row in data['agents'] if row['slug'] > after]
        return {row['slug']: {k:v for k,v in row.items() if k != 'slug'} for row in rows[:limit]}
    monkeypatch.setattr(alerts, 'list_alerts', alert_rows)
    monkeypatch.setattr(home_health, 'agent_health', health)
    return data


@pytest.mark.asyncio
@pytest.mark.parametrize('resource,field,params', [('home.alerts', 'alerts', {'limit': 9}),
                                                  ('home.agent_health', 'agents', {'limit': 8})])
async def test_home_rows_do_not_lose_byte_pressure_suffix(home_rows, monkeypatch, resource, field, params):
    cap = 1400 if field == 'alerts' else 450
    monkeypatch.setattr(tools, '_DATA_BYTES', cap)
    found = []
    for _ in range(25):
        result = await read(resource, params)
        found.extend(result['data'][field])
        assert _size(result) <= cap
        if result['next_cursor'] is None: break
        params = {**params, 'cursor': result['next_cursor']}
    else: pytest.fail('Nonterminating continuation')
    if field == 'alerts':
        expected = [dict(row, first_seen=None, last_seen=None, acknowledged_at=None, resolution_reason=None)
                    for row in home_rows[field]]
    else: expected = home_rows[field]
    assert found == expected


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['insert', 'delete', 'replace', 'reorder', 'attention'])
async def test_alert_selection_or_attention_change_requires_restart(home_rows, monkeypatch, change):
    monkeypatch.setattr(tools, '_DATA_BYTES', 1400)
    first = await read('home.alerts', {'field': 'alerts', 'limit': 9})
    cursor = first['next_cursor']
    assert cursor
    rows = home_rows['alerts']
    if change == 'insert': rows.insert(2, {**rows[-1], 'id': 'new'})
    if change == 'delete': rows.pop()
    if change == 'replace': rows[-1]['summary'] = 'changed'
    if change == 'reorder': rows[2:] = list(reversed(rows[2:]))
    if change == 'attention': rows[0]['severity'] = 'danger'
    with pytest.raises(ToolError, match='bad_args') as exc:
        await read('home.alerts', {'field': 'alerts', 'limit': 9, 'cursor': cursor})
    assert 'Restart' in exc.value.valid_arguments['hint']


@pytest.mark.asyncio
async def test_alert_snapshot_selection_is_explicit_and_small_shape_unchanged(home_rows, monkeypatch):
    small = await read('home.alerts', {'limit': 2})
    assert set(small['data']) == {'alerts', 'attention'}
    monkeypatch.setattr(tools, '_DATA_BYTES', 1400)
    first = await read('home.alerts', {'limit': 9})
    assert first['data']['selection'] == {'state': None, 'limit': 9, 'order': 'latest', 'maximum_available': 100}
    assert first['data']['page_info']['total'] == 9
    for params in ({'limit': 8}, {'state': 'resolved', 'limit': 9}, {'limit': 9, 'field': 'attention'}):
        with pytest.raises(ToolError, match='bad_args'):
            await read('home.alerts', {**params, 'cursor': first['next_cursor']})


@pytest.mark.asyncio
@pytest.mark.parametrize('part', ['row', 'attention'])
async def test_giant_alert_text_is_still_an_explicit_failure(home_rows, part):
    home_rows['alerts'][0 if part == 'attention' else 1]['detail'] = '大' * 25000
    params = {'limit': 9, 'field': 'alerts'}
    with pytest.raises(ToolError, match='too_large'):
        for _ in range(12):
            result = await read('home.alerts', params)
            if result['next_cursor'] is None:
                pytest.fail('Giant record was silently consumed')
            params['cursor'] = result['next_cursor']


@pytest.mark.asyncio
@pytest.mark.parametrize('metadata', [None, {'hint': 'private'}, {'resource': 'home.overview',
    'admin_location': '/private', 'hint': 'private'}])
async def test_untrusted_too_large_metadata_is_not_forwarded(site, monkeypatch, metadata):
    from dataclasses import replace
    from assistant import registry
    registry.load_tools()
    async def fail(actor, args):
        raise ToolError('too_large', valid_arguments=metadata)
    monkeypatch.setitem(registry.REGISTRY, 'ava_read', replace(registry.REGISTRY['ava_read'], handler=fail))
    with pytest.raises(ToolError, match='too_large') as exc:
        await read('home.overview')
    assert exc.value.valid_arguments is None


@pytest.mark.asyncio
async def test_only_fixed_remedy_survives_and_only_for_overview(site, monkeypatch):
    from dataclasses import replace
    from assistant import registry
    from .conftest import SECRET
    registry.load_tools()
    fixed = {'resource': 'home.overview', 'admin_location': '/',
             'hint': 'Complete overview exceeds the reply limit. Open Home in Admin.'}
    async def fail(actor, args):
        raise ToolError('too_large', valid_arguments={**fixed, 'raw_args': SECRET, 'provider': SECRET})
    monkeypatch.setitem(registry.REGISTRY, 'ava_read', replace(registry.REGISTRY['ava_read'], handler=fail))
    with pytest.raises(ToolError) as exc:
        await read('home.overview')
    assert exc.value.valid_arguments == fixed and SECRET not in str(exc.value.valid_arguments)
    with pytest.raises(ToolError) as exc:
        await read('home.alerts')
    assert exc.value.valid_arguments is None


@pytest.mark.asyncio
@pytest.mark.parametrize('resource', ['home.overview', 'home.alerts', 'home.agent_health'])
async def test_home_read_keeps_fresh_authority_and_group_boundary(home_rows, monkeypatch, resource):
    from dataclasses import replace
    from services import chat_authority
    from .conftest import VIEWER
    actor = chat_authority.ChatPrincipal('service', 'gateway', 'gateway', frozenset({'calls.read','config.read'}),
        False, VIEWER, channel='telegram', external_id='fixture', audience='direct')
    current = [actor]
    monkeypatch.setattr(chat_authority, 'current', lambda principal: principal == current[0])
    await read(resource, actor=actor)
    current[0] = replace(actor, capabilities=frozenset())
    with pytest.raises(ToolError, match='forbidden'):
        await read(resource, actor=actor)
    group = replace(actor, audience='call_content', group_id='fixture-group')
    current[0] = group
    with pytest.raises(ToolError, match='forbidden'):
        await read(resource, actor=group)
