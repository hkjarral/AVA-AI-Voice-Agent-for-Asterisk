"""Explicit private greeting reads never resolve a call persona."""
from contextlib import closing
import sqlite3
import pytest
from assistant.dispatcher import call_tool, ToolError
from services.principal import Principal
GRANTS = frozenset({'config.read'})
ADMIN = Principal('user', 'admin', 'admin', GRANTS, True)
VIEWER = Principal('user', 'viewer', 'viewer', GRANTS, False)
GROUP = Principal('service', 'gateway', 'gateway', GRANTS, False, ADMIN)

@pytest.fixture
def directory(tmp_path, monkeypatch):
    path = tmp_path / 'agents.db'
    monkeypatch.setenv('AGENTS_DB_PATH', str(path))
    def create(value=None, legacy=False):
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('DROP TABLE IF EXISTS agents')
            db.execute('CREATE TABLE agents(slug,display_name,provider,audio_profile,is_default,is_active' + (')' if legacy else ',greeting,prompt)'))
            db.execute('INSERT INTO agents VALUES (' + ','.join('?' for _ in range(6 if legacy else 8)) + ')', ['sample', 'Sample', 'openai', None, 1, 1] + ([] if legacy else [value, 'PRIVATE PROMPT']))
    return path, create

@pytest.mark.asyncio
@pytest.mark.parametrize('value,state', [('Hello there', 'saved'), ('', 'empty'), ('   ', 'empty'), (None, 'unset')])
async def test_explicit_admin_read_reports_saved_state_without_claiming_effective(directory, value, state):
    _, create = directory
    create(value)
    result = await call_tool(ADMIN, 'get_agent', {'slug': 'sample', 'include_greeting': True})
    assert result['saved_opening']['state'] == state
    assert result['saved_opening']['source'] == 'saved_agent'
    assert result['saved_opening']['text'] == value
    assert result['saved_opening']['effective_resolved'] is bool(value and value.strip())
    assert 'PRIVATE PROMPT' not in str(result)
    assert 'saved_opening' not in await call_tool(ADMIN, 'get_agent', {'slug': 'sample'})
    assert 'saved_opening' not in str(await call_tool(ADMIN, 'list_agents', {}))

@pytest.mark.asyncio
@pytest.mark.parametrize('principal', [VIEWER, GROUP])
async def test_non_direct_admin_never_exposes_greeting_field(directory, principal):
    _, create = directory
    create('Private welcome')
    result = await call_tool(principal, 'get_agent', {'slug': 'sample', 'include_greeting': True})
    assert 'saved_opening' not in str(result)
    assert 'Private welcome' not in str(result)

@pytest.mark.asyncio
async def test_legacy_schema_is_read_without_migration(directory):
    path, create = directory
    create(legacy=True)
    before = path.read_bytes()
    result = await call_tool(ADMIN, 'get_agent', {'slug': 'sample', 'include_greeting': True})
    assert result['saved_opening']['state'] == 'unavailable'
    assert path.read_bytes() == before

@pytest.mark.asyncio
async def test_secret_like_greeting_is_redacted_and_bounded(directory):
    _, create = directory
    create('Bearer synthetic-secret-token ' + 'Welcome ' * 10000)
    result = await call_tool(ADMIN, 'get_agent', {'slug': 'sample', 'include_greeting': True})
    assert 'synthetic-secret-token' not in str(result)
    assert '[REDACTED]' in result['saved_opening']['text']
    assert len(result['saved_opening']['text'].encode()) <= 4096
    assert result['saved_opening']['truncated'] is True

@pytest.mark.asyncio
async def test_admin_still_requires_config_read(directory):
    _, create = directory
    create('Private welcome')
    with pytest.raises(ToolError):
        await call_tool(Principal('user', 'admin', 'admin', frozenset(), True), 'get_agent', {'slug': 'sample', 'include_greeting': True})

@pytest.mark.asyncio
async def test_model_receives_requested_private_read_only_for_admin(directory):
    import json
    from assistant.model_results import model_result
    _, create = directory
    create('Hello there')
    args = {'slug': 'sample', 'include_greeting': True}
    for principal in (ADMIN, VIEWER, GROUP):
        result = await call_tool(principal, 'get_agent', args)
        wire = json.loads(model_result('get_agent', result, args))['untrusted_tool_result']
        if principal == ADMIN:
            assert wire['saved_opening']['text'] == 'Hello there'
        else:
            assert 'saved_opening' not in str(wire)

@pytest.mark.asyncio
@pytest.mark.parametrize('value', ['{"api_key":"synthetic-json-secret","message":"Hello"}', '-----BEGIN PRIVATE KEY-----\nsynthetic-pem-secret\n-----END PRIVATE KEY-----'])
async def test_structured_and_pem_secrets_remain_redacted(directory, value):
    _, create = directory
    create(value)
    result = await call_tool(ADMIN, 'get_agent', {'slug': 'sample', 'include_greeting': True})
    assert 'synthetic-json-secret' not in str(result)
    assert 'synthetic-pem-secret' not in str(result)

@pytest.mark.asyncio
async def test_deleted_agent_has_no_saved_text(directory):
    _, create = directory
    create('Hello')
    result = await call_tool(ADMIN, 'get_agent', {'slug': 'deleted', 'include_greeting': True})
    assert result == {'found': False, 'agent': None}

@pytest.fixture
def linked_dm(tmp_path, monkeypatch):
    import auth
    from chat.installations import activate, source
    from services import chat_authority, chat_links
    from services.accounts import AccountStore
    root = tmp_path / 'admin'
    root.mkdir(mode=0o700)
    monkeypatch.setenv('AAVA_ADMIN_STATE_DIR', str(root))
    monkeypatch.setattr(auth, 'USERS_PATH', str(tmp_path / 'users.json'))
    store = AccountStore()
    activate(store)
    account = store.create('greeting-admin', 'fixture-password', 'admin', ())
    code = chat_links.issue(account.id, 'telegram')['code']
    assert chat_links.redeem('telegram', 'greeting-dm', code, **source())
    person = chat_authority.resolve('telegram', 'greeting-dm', **source())
    return store, account, person

@pytest.mark.asyncio
async def test_authentic_linked_admin_dm_reads_greeting_and_fails_closed_after_role_change(directory, linked_dm):
    from assistant.model_results import model_result
    _, create = directory
    create('Private linked welcome')
    store, account, person = linked_dm
    assert person.kind == 'service' and person.on_behalf_of.is_admin
    args = {'slug': 'sample', 'include_greeting': True}
    result = await call_tool(person, 'get_agent', args)
    assert result['saved_opening']['text'] == 'Private linked welcome'
    assert 'Private linked welcome' in model_result('get_agent', result, args)
    store.create('remaining-admin', 'fixture-password', 'admin', ())
    store.update(account.id, role='viewer')
    try:
        stale = await call_tool(person, 'get_agent', args)
    except ToolError as exc:
        assert exc.code == 'forbidden'
    else:
        assert 'saved_opening' not in stale

@pytest.mark.asyncio
async def test_linked_admin_group_and_unlinked_gateway_cannot_read_greeting(directory, linked_dm):
    from dataclasses import replace
    _, create = directory
    create('Private linked welcome')
    _, _, person = linked_dm
    for scoped in (replace(person, group_id='synthetic-group', audience='call_content'), replace(person, link_id=''), replace(person, id='other-service')):
        try:
            result = await call_tool(scoped, 'get_agent', {'slug': 'sample', 'include_greeting': True})
        except ToolError as exc:
            assert exc.code == 'forbidden'
        else:
            assert 'saved_opening' not in result


def test_schema_exposes_explicit_greeting_switch(linked_dm):
    from assistant.registry import tool_schemas
    _, _, person = linked_dm
    schema = next(row['function'] for row in tool_schemas(person, frogman_available=set(), agent_tools=True) if row['function']['name'] == 'get_agent')
    assert schema['parameters']['properties']['include_greeting']['default'] is False
    assert 'include_greeting' in schema['description']


# Reuse the real signed-boundary fixture, rather than synthesizing a gateway actor.
from agent.conftest import chat_site  # noqa: E402,F401
from agent.test_agent_gateway import agent, env  # noqa: E402,F401

def test_signed_gateway_reads_saved_greeting_and_discovers_switch(directory, agent):
    _, create = directory
    create('Signed direct welcome')
    post, turn, _, _ = agent
    context = post('context', env(turn)).json()
    schema = next(row['function'] for row in context['tools'] if row['function']['name'] == 'get_agent')
    assert 'include_greeting' in schema['parameters']['properties']
    response = post('tool', env(turn, name='get_agent', arguments={'slug': 'sample', 'include_greeting': True}))
    assert response.status_code == 200
    assert 'Signed direct welcome' in response.text


@pytest.mark.asyncio
async def test_inherited_greeting_uses_runtime_resolver_read_only(directory, monkeypatch):
    from types import SimpleNamespace
    from src.config import LLMConfig
    import src.config
    path, create = directory
    create(None)
    with sqlite3.connect(path) as db:
        db.execute("UPDATE agents SET provider='deepgram'")
    config = SimpleNamespace(default_provider='deepgram', active_pipeline=None, pipelines={},
                             providers={'deepgram': {'type':'deepgram', 'greeting':'Provider default welcome'}},
                             llm=LLMConfig(initial_greeting='LLM default welcome'))
    monkeypatch.setattr(src.config, 'load_config', lambda path: config)
    before = path.read_bytes()
    result = await call_tool(ADMIN, 'get_agent', {'slug':'sample','include_greeting':True})
    opening = result['saved_opening']
    assert opening['state'] == 'unset'
    assert opening['effective_text'] == 'Provider default welcome'
    assert opening['effective_source'] == 'provider:deepgram'
    assert opening['display_text'] == 'Greeting: uses the default greeting (Provider default welcome)'
    assert path.read_bytes() == before
