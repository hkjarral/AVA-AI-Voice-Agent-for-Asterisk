import asyncio
import json

import pytest
from pydantic import BaseModel, Field

from assistant import registry
from assistant.dispatcher import ToolError, call_tool
from assistant.redaction import redact_for
from assistant.testing import FakePrincipal, fake_tool


class Input(BaseModel):
    count: int = Field(ge=1, le=10)


class Output(BaseModel):
    text: str


@pytest.fixture(autouse=True)
def isolated_registry(monkeypatch):
    monkeypatch.setattr(registry, 'REGISTRY', {})
    monkeypatch.setattr(registry, '_BUILTINS', ())


reader = FakePrincipal('calls.read')
content = FakePrincipal('calls.read', 'calls.content')


@pytest.mark.asyncio
async def test_grants_precede_validation_and_handlers_receive_validated_inputs():
    calls = []
    @registry.tool('example', capability='calls.read', args=Input, returns=Output, summary='Read a count')
    async def example(actor, args):
        calls.append((actor, args))
        return {'text': str(args.count)}

    for principal, name, arguments, code in [
        (reader, 'missing', {}, 'unknown_tool'), (FakePrincipal(), 'example', {'count': 16}, 'forbidden'),
        (reader, 'example', {'count': 16}, 'bad_args'), (reader, 'example', {'count': 1, 'token': 'fixture'}, 'bad_args'),
        (reader, 'example', [], 'bad_args'),
    ]:
        with pytest.raises(ToolError) as error:
            await call_tool(principal, name, arguments)
        assert error.value.code == code and str(error.value) == code
    assert calls == []
    assert await call_tool(reader, 'example', {'count': 4}) == {'text': '4'}
    assert calls[0][0] is reader and isinstance(calls[0][1], Input)
    assert registry.tool_schemas(FakePrincipal()) == []
    schema, = registry.tool_schemas(reader)
    assert schema['type'] == 'function' and schema['function']['name'] == 'example'
    assert schema['function']['parameters']['properties']['count']['maximum'] == 10


@pytest.mark.asyncio
@pytest.mark.parametrize('failure,code', [('bad output','failed'),('exception','failed'),('unsafe tool error','failed'),
                                         ('forbidden','forbidden')])
async def test_failures_do_not_disclose_diagnostics(failure, code, caplog):
    @registry.tool('example', capability='calls.read', args=Input, returns=Output, summary='Fail safely')
    async def fail(*_):
        if failure == 'bad output': return {'bad': 'fixture-private-diagnostic'}
        if failure == 'forbidden': raise ToolError('forbidden')
        if failure == 'unsafe tool error': raise ToolError('fixture-private-diagnostic')
        raise RuntimeError('fixture-private-diagnostic')

    with pytest.raises(ToolError) as error:
        await call_tool(reader, 'example', {'count': 1})
    assert str(error.value) == code and error.value.__context__ is None
    assert 'fixture-private-diagnostic' not in caplog.text


def test_fake_tool_cleanup_duplicates_and_trusted_loader(monkeypatch):
    calls = []
    monkeypatch.setattr(registry, '_BUILTINS', ('trusted.z', 'trusted.a'))
    monkeypatch.setattr(registry, 'import_module', calls.append)
    with fake_tool():
        with pytest.raises(ValueError):
            with fake_tool(): pass
        assert registry.tool_schemas(reader)[0]['function']['name'] == 'fake_echo'
    assert registry.REGISTRY == {} and calls == ['trusted.z','trusted.a']


@pytest.mark.asyncio
async def test_size_checked_after_sanitizing_and_trimming_lists():
    class Result(BaseModel):
        text: str
        items: list[str]

    payload = {'text': '', 'items': [str(i)+'🍎'*900 for i in range(100)]}
    @registry.tool('list', capability='calls.read', args=Input, returns=Result, summary='List results')
    async def items(*_): return payload

    result = await call_tool(reader, 'list', {'count': 1})
    assert 0 < len(result['items']) < 100 and payload['items'][:len(result['items'])] == result['items']
    assert len(json.dumps(result, ensure_ascii=False, separators=(',', ':')).encode()) <= 65536
    payload['text'] = '🍎'*17000
    with pytest.raises(ToolError, match='^too_large$'):
        await call_tool(reader, 'list', {'count': 1})


@pytest.mark.asyncio
async def test_test_helper_goes_through_real_dispatch():
    with fake_tool():
        assert await call_tool(reader, 'fake_echo', {'text':'hello'}) == {'text':'hello'}


def test_redacts_primitive_list_values_dynamic_keys_identity_echoes_and_embedded_secret():
    private = 'synthetic-canary-value'
    pii = 'Synthetic Customer'
    value = {
        'AAVA_EXPORT_DB_URL':'postgres://user:private@fixture.local/db', 'API_KEY':private,
        'caller_name':pii, 'public_notes_list':[private, pii, 'sk-abcdefghijklmnopqrs'],
        'public':{pii: [private], 'someone@example.invalid':[pii], private:'harmless'},
        'mixed':[{'msg':'Login for '+pii+' used '+private}, 'Basic c3ludGhldGljOmZpeHR1cmU='],
        'agent_slug':'reception', 'time':'2026-11-24T23:20:00Z', 'call_id':'1700000101.23',
    }
    for principal in (reader, content):
        result = redact_for(principal, value)
        serialized = json.dumps(result)
        for hidden in (private, pii, '@example.invalid', 'sk-abcdefghijklmnopqrs', 'c3ludG', 'user:private'):
            assert hidden not in serialized
        assert result['API_KEY'] == '[REDACTED]' and result['agent_slug'] == 'reception'
        assert result['time'] == value['time'] and result['call_id'] == value['call_id']


def test_granted_phone_and_transcript_preserve_only_permitted_information():
    doc={'caller_number':'+1 (202) 555-0161','called_number':12025550162,
         'conversation_history':[{'role':'caller','content':'Our hours are nine. TOKEN=synthetic-fixture-key'}],
         'observations':['Dial +1 202 555 0161', 'Call customer@example.invalid'],
         'duration_seconds':42}
    viewer=redact_for(reader, doc)
    assert viewer['caller_number'].endswith('0161') and '202' not in viewer['caller_number']
    assert str(viewer['called_number']).endswith('0162') and '202' not in str(viewer['called_number'])
    assert 'conversation_history' not in viewer and '202' not in viewer['observations'][0]
    privileged=redact_for(content, doc)
    assert privileged['caller_number']==doc['caller_number']
    assert 'Our hours are nine.' in privileged['conversation_history'][0]['content']
    assert 'synthetic-fixture-key' not in str(privileged) and '@example.invalid' not in str(privileged)
    assert privileged['duration_seconds'] == 42


@pytest.mark.asyncio
async def test_dispatch_cancel_propagates():
    @registry.tool('cancel', capability='calls.read', args=Input, returns=Output, summary='Cancel')
    async def stop(*_): raise asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError): await call_tool(reader,'cancel',{'count':1})


def test_embedded_json_and_validated_fields_share_known_private_literals():
    secret = 'private-fixture-for-reflection'
    data = {'api_key': secret, 'metadata': json.dumps({'public': [secret, {'answer': secret}]}),
            'structured': json.dumps({'api_key': 'another-private-fixture'}), 'tail': 'another-private-fixture'}
    cleaned = redact_for(reader, data, source={'legacy_field': 'ordinary'})
    assert secret not in str(cleaned) and 'another-private-fixture' not in str(cleaned)


def test_preserves_public_agent_names_but_hides_nested_contact_names_and_echoes():
    doc = {'agent': {'name': 'Reception'}, 'customer': {'name': 'Synthetic Customer'},
           'line': 'Asked Synthetic Customer for a time', 'caller_id_name': 'Synthetic Caller',
           'contacts': [{'firstName':'SyntheticFirst'}], 'echo': ['SyntheticFirst','Synthetic Caller']}
    value = redact_for(content, doc)
    assert value['agent'] == {'name':'Reception'}
    for private in ('Synthetic Customer','Synthetic Caller','SyntheticFirst'):
        assert private not in str(value)


def test_binding_named_credentials_and_separate_cli_arguments_do_not_leak():
    doc={'settings': [{'name': 'API_SECRET', 'value': 'bound-private-value'}],
         'command': ['helper','--api-key','flag-private-value'],
         'echo': ['bound-private-value and flag-private-value']}
    cleaned=redact_for(content, doc)
    assert 'bound-private-value' not in str(cleaned) and 'flag-private-value' not in str(cleaned)


def test_public_revision_metadata_and_markers_keep_their_declared_types():
    data={'has_secret_change': True, 'change': {'path': 'voice', 'before': {'secret': True}, 'after': 'ready'}}
    assert redact_for(reader, data) == data
    assert redact_for(reader, {'has_secret_change':'not a boolean'})['has_secret_change'] == '[REDACTED]'


def test_content_grant_cannot_restore_a_credential_reused_as_a_number():
    data={'api_key':'2025550161', 'passcode':12025550162,
          'caller_number':'2025550161', 'called_number':12025550162, 'echo':[12025550162]}
    result=str(redact_for(content, data))
    assert '2025550161' not in result and '12025550162' not in result


def test_long_revision_values_keep_the_small_neighbor_and_report_original_lengths():
    from assistant.dispatcher import _bounded
    changes = [{"path": "prompt", "before": "a" * 38000, "after": "b" * 38000},
               {"path": "voice", "before": "one", "after": "two"}]
    result = _bounded({"found": True, "revision": {"changes": changes}})
    actual = result["revision"]["changes"]
    assert len(actual) == 2 and actual[1] == changes[1]
    for field in ("before", "after"):
        assert actual[0][field]["truncated"] is True
        assert actual[0][field]["original_length"] == 38000
    assert result["truncated"] is True and result.get("omitted", 0) == 0


@pytest.mark.parametrize(("rows", "identity", "cursor"), [("revisions", "rev", "next_before"), ("agents", "slug", "next_after")])
def test_bounded_page_cursor_resumes_after_last_row_actually_returned(rows, identity, cursor):
    from assistant.dispatcher import _bounded
    page = [{identity: 100 - i if identity == "rev" else f"slug-{i:02d}", "description":"x"*3500} for i in range(40)]
    result = _bounded({rows:page,cursor:None})
    assert 0 < len(result[rows]) < len(page) and result["truncated"]
    assert result["omitted"] == len(page)-len(result[rows])
    assert result[cursor] == result[rows][-1][identity]
