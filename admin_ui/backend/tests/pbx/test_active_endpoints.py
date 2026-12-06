"""Invented local SIP fixture shapes; no native PBX access in tests."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from fastapi import HTTPException
from pbx_helper import catalog, ctl, ops
from services import pbx_catalog

SAMPLES = json.loads(Path(__file__).with_name('active_endpoint_samples.json').read_text())


def test_native_static_contact_is_not_limited_by_dynamic_registration_maximum():
    static = SAMPLES['before'].replace('synthetic-busy                                     1', 'synthetic-busy                                     0').replace('synthetic-idle                                     1', 'synthetic-idle                                     0')
    result = catalog.parse('endpoints', static, listing_schema=2)
    assert result['not_in_use_endpoints'] == 2 and result['listed_contacts'] == 2


def test_active_schema3_is_counts_only_and_older_schemas_stay_closed():
    for schema in (1, 2):
        with pytest.raises(ctl.UnrecognisedOutput):
            catalog.parse('endpoints', SAMPLES['during'], listing_schema=schema)
    result = catalog.parse('endpoints', SAMPLES['during'], listing_schema=3)
    assert result == dict(schema_version=3, observed_endpoints=2, unavailable_endpoints=0,
                         not_in_use_endpoints=1, in_use_endpoints=1, active_channels=1,
                         listed_contacts=2, available_contacts=0, nonqualified_contacts=2,
                         unavailable_contacts=0, inventory_complete=True)
    assert pbx_catalog.validate('endpoints', result, listing_schema=3) == result
    from assistant.tools.pbx_catalog import Result
    assert Result.model_validate(dict(coverage='known', data=result)).data.model_dump() == result
    assert 'synthetic' not in json.dumps(result) and 'Wait' not in json.dumps(result)


@pytest.mark.parametrize('phase', ['before', 'after'])
def test_schema3_idle_has_explicit_zero_in_use(phase):
    result = catalog.parse('endpoints', SAMPLES[phase], listing_schema=3)
    assert result['in_use_endpoints'] == result['active_channels'] == 0
    assert result['not_in_use_endpoints'] == 2


@pytest.mark.parametrize('old,new', [
    ('In use        1 of inf', 'Busy          1 of inf'),
    ('In use        1 of inf', 'In use        2 of inf'),
    ('Up            00:00:00', 'Ringing       00:00:00'),
    ('PJSIP/synthetic-busy-00000000/Wait', 'PJSIP/synthetic-idle-00000000/Wait'),
    ('        Exten: wait                      CLCID: "" <>\n', ''),
    ('    Channel: PJSIP/synthetic-busy-00000000/Wait                  Up            00:00:00   \n', ''),
    ('Objects found: 2', 'Objects found: 1'),
])
def test_unknown_or_inconsistent_active_layouts_are_refused(old, new):
    assert old in SAMPLES['during']
    with pytest.raises(ctl.UnrecognisedOutput):
        catalog.parse('endpoints', SAMPLES['during'].replace(old, new), listing_schema=3)


def test_helper_schema3_is_endpoints_only(monkeypatch):
    monkeypatch.setattr(ctl, 'run', lambda *args, **kwargs: SAMPLES['during'])
    result = ops.dispatch({'op': 'catalog_read', 'check': 'endpoints', 'listing_schema': 3})
    assert result['in_use_endpoints'] == 1
    for key in ('contacts', 'queues', 'modules'):
        with pytest.raises(ops.OperationError):
            ops._validate({'op': 'catalog_read', 'check': key, 'listing_schema': 3})


@pytest.mark.asyncio
async def test_schema3_needs_calls_read_before_helper(monkeypatch):
    observe = AsyncMock()
    monkeypatch.setattr(pbx_catalog, '_observe', observe)
    person = SimpleNamespace(kind='user', has=lambda grant: grant == 'config.read')
    with pytest.raises(HTTPException) as error:
        await pbx_catalog.read(person, 'endpoints', listing_schema=3)
    assert error.value.status_code == 403
    observe.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('revoked', ['calls.read', 'config.read'])
async def test_schema3_permission_rechecked_after_io(monkeypatch, revoked):
    grants = {'config.read', 'calls.read'}
    person = SimpleNamespace(kind='user', has=lambda grant: grant in grants)
    async def observe(*args, **kwargs):
        grants.remove(revoked)
        return {'coverage': 'known', 'data': {'must_not_escape': True}}
    monkeypatch.setattr(pbx_catalog, '_observe', observe)
    monkeypatch.setattr(pbx_catalog, 'enabled', lambda key: True)
    monkeypatch.setattr(pbx_catalog, '_pending', None)
    with pytest.raises(HTTPException) as error:
        await pbx_catalog.read(person, 'endpoints', listing_schema=3)
    assert error.value.status_code == 403


@pytest.mark.parametrize('field,value', [
    ('active_channels', 0), ('in_use_endpoints', 0), ('inventory_complete', False),
    ('not_in_use_endpoints', 2), ('in_use_endpoints', True),
])
def test_corrupt_schema3_reply_is_not_accepted(field, value):
    data = catalog.parse('endpoints', SAMPLES['during'], listing_schema=3)
    with pytest.raises(ValueError):
        pbx_catalog.validate('endpoints', {**data, field: value}, listing_schema=3)


@pytest.mark.asyncio
async def test_tool_schema3_requires_calls_read_and_rechecks_before_result(monkeypatch):
    from assistant.tools import pbx_catalog as tool
    from assistant.dispatcher import ToolError
    grants = {'config.read'}
    person = SimpleNamespace(kind='user', has=lambda grant: grant in grants)
    reader = AsyncMock(return_value={'coverage': 'unknown', 'data': None, 'reason': 'disabled'})
    monkeypatch.setattr(pbx_catalog, 'read', reader)
    args = tool.Read(command='pjsip show endpoints', listing_schema=3)
    with pytest.raises(ToolError):
        await tool.curated_read(person, args)
    reader.assert_not_awaited()
    grants.add('calls.read')
    await tool.curated_read(person, args)
    assert reader.call_args.kwargs == {'listing_schema': 3}
    async def revoke(*args, **kwargs):
        grants.remove('calls.read')
        return {'coverage': 'known', 'data': {'private': 'must not return'}}
    monkeypatch.setattr(pbx_catalog, 'read', revoke)
    with pytest.raises(ToolError):
        await tool.curated_read(person, args)


@pytest.mark.asyncio
@pytest.mark.parametrize('audience', ['counts', 'call_content'])
async def test_group_chat_cannot_gain_active_endpoint_read(monkeypatch, audience):
    from assistant.tools import pbx_catalog as tool
    from assistant.dispatcher import ToolError
    from services.chat_authority import ChatPrincipal
    from services.principal import Principal
    from services import chat_authority

    person = Principal('user', 'invented', 'Admin', frozenset({'config.read', 'calls.read', 'calls.content'}), True)
    principal = ChatPrincipal('service', 'gateway', 'gateway', person.capabilities, False,
                              person, channel='slack', audience=audience)
    monkeypatch.setattr(chat_authority, 'current', lambda principal: True)
    reader = AsyncMock()
    monkeypatch.setattr(pbx_catalog, 'read', reader)
    with pytest.raises(ToolError):
        await tool.curated_read(principal, tool.Read(command='pjsip show endpoints', listing_schema=3))
    reader.assert_not_awaited()


@pytest.mark.parametrize('command', ['core show uptime', 'pjsip show contacts', 'core show taskprocessors', 'module show', 'queue show'])
def test_explicit_schema3_nonendpoint_form_rejected_in_api_and_tool(command):
    from pydantic import ValidationError
    from api.pbx_catalog import Read as ApiRead
    from assistant.tools.pbx_catalog import Read as ToolRead

    for model in (ApiRead, ToolRead):
        with pytest.raises(ValidationError):
            model(command=command, listing_schema=3)
    # The existing tool default is compatible with ordinary non-PJSIP displays.
    assert ToolRead(command=command).listing_schema == 2
