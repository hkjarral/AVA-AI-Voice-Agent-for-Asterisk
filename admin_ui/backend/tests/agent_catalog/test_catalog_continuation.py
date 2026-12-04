"""Catalog pages preserve full records and never advance past unseen evidence."""
import pytest

from assistant.dispatcher import call_tool
from assistant.tools import catalog as tools
from .conftest import ADMIN


async def pages(resource, params=None, *, maximum=100):
    params = dict(params or {})
    found = []
    for _ in range(maximum):
        page = await call_tool(ADMIN, 'ava_read', {'resource': resource, 'params': params})
        found.append(page)
        if page['next_cursor'] is None:
            return found
        params['cursor'] = page['next_cursor']
    pytest.fail('Continuation did not terminate within the synthetic bound')


@pytest.mark.asyncio
async def test_byte_shortened_adapter_page_does_not_skip_unemitted_call_rows(site, monkeypatch):
    expected_pages = await pages('calls.list', {'page_size': 2})
    expected = [row for page in expected_pages for row in page['data']['calls']]
    monkeypatch.setattr(tools, '_DATA_BYTES', 900)
    result = await pages('calls.list', {'page_size': 2})
    actual = [row for page in result for row in page['data']['calls']]
    assert actual == expected
    assert all(page['data']['total'] == len(expected) for page in result)


@pytest.mark.asyncio
async def test_large_knowledge_tree_has_readable_full_item_continuation(site, monkeypatch):
    from catalog.adapters import knowledge
    entries = [{'path': f'General/note-{index:03}.md', 'folder': 'General', 'title': '多"\\' * 20 + str(index),
                'size': 10, 'mtime_ns': 1} for index in range(20)]
    monkeypatch.setattr(knowledge, '_tree', lambda: {'folders': ['General'], 'entries': entries})
    monkeypatch.setattr(tools, '_DATA_BYTES', 900)
    result = await pages('knowledge.tree')
    assert [row for page in result for row in page['data']['entries']] == entries
    assert len(result) > 1 and all(isinstance(page['data']['entries'], list) for page in result)


@pytest.mark.asyncio
async def test_large_filter_list_has_usable_continuation_instead_of_lost_suffix(site, monkeypatch):
    values = ['provider-' + str(index).zfill(3) + '-多' * 15 for index in range(40)]
    async def distinct(column):
        return values if column == 'provider_name' else []
    monkeypatch.setattr(site, 'get_distinct_values', distinct)
    monkeypatch.setattr(tools, '_DATA_BYTES', 900)
    result = await pages('calls.filters')
    assert [value for page in result for value in page['data']['providers']] == values
    assert len(result) > 1


@pytest.mark.asyncio
@pytest.mark.parametrize('resource, fields', [('knowledge.tree', ('folders', 'entries')),
                                             ('calls.filters', ('providers', 'pipelines', 'contexts', 'outcomes'))])
async def test_typed_pages_reconstruct_all_fields_with_complete_source_counts(site, monkeypatch, resource, fields):
    from catalog.adapters import knowledge
    if resource == 'knowledge.tree':
        source = {'folders': [f'Folder-{index}' for index in range(9)],
                  'entries': [{'path': f'General/{index}.md', 'folder': 'General', 'title': '多"\\' * 20,
                               'size': 10, 'mtime_ns': 1} for index in range(12)]}
        monkeypatch.setattr(knowledge, '_tree', lambda: source)
    else:
        source = {name: [name + '-' + str(index) for index in range(9)] for name in fields}
        columns = dict(zip(('provider_name', 'pipeline_name', 'context_name', 'outcome'), fields))
        async def distinct(column):
            return source[columns[column]]
        monkeypatch.setattr(site, 'get_distinct_values', distinct)
    monkeypatch.setattr(tools, '_DATA_BYTES', 900)
    result = await pages(resource, {'limit': 3})
    assert {field: [row for page in result for row in page['data'][field]] for field in fields} == source
    totals = {field: len(source[field]) for field in fields}
    for page in result:
        info = page['data']['page_info']
        assert info['totals'] == totals and info['total'] == totals[info['field']]
        assert info['returned'] == len(page['data'][info['field']]) and info['returned'] <= 3
        assert all(not page['data'][field] for field in fields if field != info['field'])
        from assistant.dispatcher import _size
        assert _size(page) <= 900
    selected = fields[-1]
    selection = await pages(resource, {'field': selected, 'limit': 2})
    assert [row for page in selection for row in page['data'][selected]] == source[selected]
    assert all(page['data']['page_info']['field'] == selected for page in selection)


@pytest.mark.asyncio
async def test_shortened_agent_pages_use_last_emitted_slug(site, monkeypatch):
    import os
    import sqlite3
    with sqlite3.connect(os.environ['AGENTS_DB_PATH']) as db:
        for index in range(20):
            db.execute('INSERT INTO agents(slug,display_name,provider,voice,audio_profile,is_active,is_default) VALUES(?,?,?,?,?,1,0)',
                       (f'agent-{index:03}', '多' * 30, 'fixture', 'voice', 'telephony'))
    expected = [row for page in await pages('agents.list', {'limit': 10}) for row in page['data']['agents']]
    monkeypatch.setattr(tools, '_DATA_BYTES', 900)
    actual = [row for page in await pages('agents.list', {'limit': 10}) for row in page['data']['agents']]
    assert actual == expected and len(actual) == 21


@pytest.mark.asyncio
async def test_shortened_revision_pages_use_last_emitted_revision(site, monkeypatch):
    from assistant.tools import changes
    headers = [{'rev': 20-index, 'ts': '2026-12-04', 'target': 'agent:fixture', 'summary': '多"\\' * 20,
                'state': 'approved', 'actor_type': 'user', 'has_secret_change': False} for index in range(12)]
    def read(args, admin):
        matching = [row for row in headers if args.before is None or row['rev'] < args.before]
        selected = matching[:args.limit]
        return {'revisions': selected, 'next_before': selected[-1]['rev'] if len(matching) > len(selected) else None}
    monkeypatch.setattr(changes, '_page', read)
    expected = [row for page in await pages('changes.list', {'limit': 5}) for row in page['data']['revisions']]
    monkeypatch.setattr(tools, '_DATA_BYTES', 900)
    actual = [row for page in await pages('changes.list', {'limit': 5}) for row in page['data']['revisions']]
    assert actual == expected and len(actual) == 12


@pytest.mark.asyncio
@pytest.mark.parametrize('resource, params', [('knowledge.tree', {'field': 'entries', 'cursor': 'folders:a'}),
                                             ('calls.filters', {'cursor': 'entries:a'}),
                                             ('calls.list', {'cursor': 'offset:123'}),
                                             ('knowledge.tree', {'limit': 51})])
async def test_invalid_or_cross_field_cursors_fail_closed(site, resource, params):
    from assistant.dispatcher import ToolError
    with pytest.raises(ToolError, match='bad_args'):
        await call_tool(ADMIN, 'ava_read', {'resource': resource, 'params': params})


@pytest.mark.asyncio
async def test_intrinsically_large_filter_label_remains_an_explicit_open_failure(site):
    from assistant.dispatcher import ToolError
    from .conftest import NOW
    from src.core.call_history import CallRecord
    value = '大' * 25000
    assert await site.save(CallRecord(call_id='large-label', start_time=NOW, end_time=NOW, provider_name=value, context_name='desk',
                               outcome='completed', routing_method='ai_agent'))
    assert value in await site.get_distinct_values('provider_name')  # No source length constraint.
    with pytest.raises(ToolError, match='too_large'):
        await pages('calls.filters', {'field': 'providers'})


@pytest.mark.asyncio
async def test_paged_call_rows_keep_existing_redaction_and_audience_limits(site, monkeypatch):
    import json
    from types import SimpleNamespace
    from assistant.dispatcher import ToolError
    from .conftest import VIEWER, SECRET, NUMBERS
    monkeypatch.setattr(tools, '_DATA_BYTES', 900)
    params, rows = {'page_size': 2}, []
    for _ in range(10):
        page = await call_tool(VIEWER, 'ava_read', {'resource': 'calls.list', 'params': params})
        rows.extend(page['data']['calls'])
        if page['next_cursor'] is None:
            break
        params['cursor'] = page['next_cursor']
    text = json.dumps(rows, ensure_ascii=False)
    assert len(rows) == 4 and SECRET not in text and 'Fixture Caller' not in text
    assert not any(number in text for number in NUMBERS)
    counts = SimpleNamespace(kind='service', audience='counts', has=lambda capability: True)
    with pytest.raises(ToolError, match='forbidden'):
        await tools.ava_read(counts, tools.ReadArgs(resource='calls.filters', params={'cursor': 'providers:a'}))


@pytest.mark.asyncio
async def test_static_stage_projection_does_not_copy_unbounded_observation_prose(site, monkeypatch):
    from types import SimpleNamespace
    from src.core.call_stages import _FIRST, STAGES
    from assistant.dispatcher import _size
    huge = 'UNTRUSTED_STAGE_DETAIL_' * 5000
    observed = {'source': 'asterisk', 'at_ms': 2**63-1, 'detail': huge, 'error_class': huge}
    block = {'v': 1, 'complete': True, 'events': {event: observed for event, _ in _FIRST.values()},
             'tools': [{'source': 'engine', 'end_ms': 2**63-1, 'status': 'failed', 'detail': huge}],
             'transfer': {**observed, 'state': 'failed'}, 'hangup': {**observed, 'side': 'remote', 'cause': '999'}}
    async def record(_):
        return SimpleNamespace(diagnostics_snapshot={'stage_events': block})
    monkeypatch.setattr(site, 'get_by_call_id', record)
    page = await call_tool(ADMIN, 'ava_read', {'resource': 'calls.stages', 'params': {'call_id': 'call-a'}})
    assert len(page['data']['stages']) == len(STAGES)
    assert _size(page) < 8192 and 'UNTRUSTED_STAGE_DETAIL_' not in str(page)
    assert page['truncated'] is False and page['next_cursor'] is None


@pytest.mark.asyncio
@pytest.mark.parametrize('resource, field', [('knowledge.tree', 'entries'), ('calls.filters', 'providers')])
@pytest.mark.parametrize('change', ['insert', 'delete', 'replace', 'reorder'])
async def test_changed_typed_source_requires_explicit_restart(site, monkeypatch, resource, field, change):
    from assistant.dispatcher import ToolError
    from catalog.adapters import knowledge
    if resource == 'knowledge.tree':
        rows = [{'path': f'General/{index}.md', 'folder': 'General', 'title': f'Note {index}',
                 'size': 10, 'mtime_ns': 1} for index in range(8)]
        monkeypatch.setattr(knowledge, '_tree', lambda: {'folders': ['General'], 'entries': rows})
        replacement = {'path': 'General/new.md', 'folder': 'General', 'title': 'New note', 'size': 10, 'mtime_ns': 1}
    else:
        rows = ['provider-' + str(index) for index in range(8)]
        async def distinct(column):
            return rows if column == 'provider_name' else []
        monkeypatch.setattr(site, 'get_distinct_values', distinct)
        replacement = 'new-provider'
    args = {'resource': resource, 'params': {'field': field, 'limit': 2}}
    first = await call_tool(ADMIN, 'ava_read', args)
    assert first['next_cursor']
    if change == 'insert':
        rows.insert(0, replacement)
    elif change == 'delete':
        rows.pop(0)
    elif change == 'replace':
        rows[-1] = replacement
    else:
        rows[-2], rows[-1] = rows[-1], rows[-2]
    with pytest.raises(ToolError, match='bad_args') as stale:
        await call_tool(ADMIN, 'ava_read', {**args, 'params': {**args['params'], 'cursor': first['next_cursor']}})
    guide = stale.value.valid_arguments
    assert guide['resource'] == resource and 'cursor' not in guide['params']
    assert 'without cursor' in guide['hint']
    restarted = await call_tool(ADMIN, 'ava_read', {'resource': guide['resource'], 'params': guide['params']})
    assert restarted['data']['page_info']['start'] == 0
    assert restarted['data']['page_info']['total'] == len(rows)


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['selection', 'limit', 'field', 'position'])
async def test_cursor_is_bound_to_field_selection_and_query(site, monkeypatch, change):
    from assistant.dispatcher import ToolError
    async def distinct(column):
        return [column + '-' + str(index) for index in range(4)]
    monkeypatch.setattr(site, 'get_distinct_values', distinct)
    args = {'resource': 'calls.filters', 'params': {'limit': 1}}
    first = await call_tool(ADMIN, 'ava_read', args)
    cursor = first['next_cursor']
    params = {**args['params'], 'cursor': cursor}
    if change == 'selection':
        params['field'] = 'providers'
    elif change == 'limit':
        params['limit'] = 2
    elif change == 'field':
        params['cursor'] = cursor.replace('providers:', 'pipelines:', 1)
    else:
        parts = cursor.split(':')
        parts[1] = 'z'
        params['cursor'] = ':'.join(parts)
    with pytest.raises(ToolError, match='bad_args') as stale:
        await call_tool(ADMIN, 'ava_read', {**args, 'params': params})
    assert 'without cursor' in stale.value.valid_arguments['hint']


@pytest.mark.asyncio
async def test_typed_cursor_never_bypasses_current_resource_permission(site, monkeypatch):
    from assistant.dispatcher import ToolError
    from assistant.testing import FakePrincipal
    from catalog.adapters import knowledge
    rows = [{'path': f'General/{index}.md', 'folder': 'General', 'title': 'Note', 'size': 10, 'mtime_ns': 1}
            for index in range(3)]
    monkeypatch.setattr(knowledge, '_tree', lambda: {'folders': ['General'], 'entries': rows})
    args = {'resource': 'knowledge.tree', 'params': {'field': 'entries', 'limit': 1}}
    first = await call_tool(ADMIN, 'ava_read', args)
    def must_not_read():
        pytest.fail('Permission must be checked before reading the continued source')
    monkeypatch.setattr(knowledge, '_tree', must_not_read)
    with pytest.raises(ToolError, match='forbidden'):
        await call_tool(FakePrincipal('calls.read'), 'ava_read',
                        {**args, 'params': {**args['params'], 'cursor': first['next_cursor']}})


def test_typed_cursor_version_is_resource_bound():
    from catalog.paging import SourceChanged, field_page
    data = {'entries': ['one', 'two', 'three']}
    query = {'field': 'entries', 'limit': 1}
    first = field_page(data, ('entries',), actor=ADMIN, resource='knowledge.tree', query=query,
                       field='entries', limit=1)
    with pytest.raises(SourceChanged):
        field_page(data, ('entries',), actor=ADMIN, resource='other.tree', query=query,
                   field='entries', limit=1, cursor=first['next_cursor'])
