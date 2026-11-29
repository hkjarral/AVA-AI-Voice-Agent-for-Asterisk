from pathlib import Path
import json
import os
from secrets import token_hex
from unittest.mock import patch

import pytest

from agents_store import AgentsStore
from services.revisions import Actor, RevisionStore


ALICE = Actor('alice', 'user')


@pytest.fixture
def stores(tmp_path, monkeypatch):
    monkeypatch.setenv('AGENTS_DB_PATH', str(tmp_path / 'agents.db'))
    with AgentsStore() as agents:
        yield agents, RevisionStore()


def test_public_writes_track_only_changed_fields_and_keep_noops(stores):
    from services.agent_writes import write_agent
    from services.config_actor import actor_scope

    agents, history = stores
    with actor_scope(ALICE):
        agents.create(display_name='Sales', provider='local', prompt='Hi')
    base = history.last_committed('agent:sales')
    assert base.actor_id == 'alice'
    row, rev = write_agent('update', 'sales', {'greeting': 'Hello'}, actor=ALICE, summary='Greeting')
    assert history.get(rev).changes == [{'path': 'greeting', 'before': None, 'after': 'Hello'}]
    assert write_agent('update', 'sales', {'greeting': 'Hello'}, actor=ALICE, summary='Again') == (row, rev)
    assert agents.get_by_slug('sales') == row
    assert len(history.list()) == 2


def test_default_changes_audit_each_sibling_and_restore_deleted_identity(stores):
    from services.agent_writes import agent_snapshot, restore_agents, write_agent

    agents, history = stores
    first = agents.create(display_name='First', provider='local', prompt='One', notes='Operator note')
    agents.create(display_name='Second', provider='local', prompt='Two')
    old = agent_snapshot('first')
    original_second = agent_snapshot('second')
    deleted, rev = write_agent('delete', 'first', {}, actor=ALICE, summary='Remove')
    assert deleted is None
    assert {c['path'] for c in history.get(rev).changes} == set(old)
    assert all(c['after'] == {'missing': True} for c in history.get(rev).changes)
    group = history.group(rev)
    assert {r.target for r in group} == {'agent:first', 'agent:second'}
    sibling = next(r for r in group if r.target == 'agent:second')
    assert sibling.changes == [{'path': 'is_default', 'before': 0, 'after': 1}]
    restored = restore_agents({'first': old, 'second': original_second}, actor=ALICE, summary='Restore', undo_of=rev)
    assert agents.get_by_slug('first') == first
    assert agents.get_default()['id'] == first['id']
    assert len(restored) == 2 and all(history.get(r).undo_of == rev for r in restored.values())


def test_agent_extra_json_secret_never_reaches_journal(stores):
    agents, history = stores
    secret = token_hex()
    agents.create(display_name='Nested', provider='local', prompt='Hi', extra_json=json.dumps({'headers': {'X-Custom': secret}}))
    record = history.last_committed('agent:nested')
    assert record.has_secret_change
    assert secret not in json.dumps([record.changes, record.inverse])
    from api.agents import AgentOut
    raw = agents.get_by_slug('nested')
    assert secret in raw['extra_json']
    assert secret not in AgentOut.model_validate(raw).model_dump_json()


def test_failed_history_preparation_rolls_back_agent_and_default(stores):
    agents, history = stores
    a = agents.create(display_name='A', provider='local', prompt='Hi')
    agents.create(display_name='B', provider='local', prompt='Hi')
    with patch('services.config_writers.record_writes', side_effect=OSError('fixture storage failure')):
        with pytest.raises(OSError):
            agents.delete('a')
    assert agents.get_default() == a
    assert len(history.list()) == 2


def test_import_never_commits_revisions_for_unpublished_agents(stores, tmp_path, monkeypatch):
    from agents_migration import migrate_if_needed
    import yaml

    op = tmp_path / 'relocated'
    config = tmp_path / 'contexts.yaml'
    config.write_text(yaml.safe_dump({'contexts': {'Special': {'prompt': 'Hi', 'provider': 'local'}}}))
    rename = os.replace
    def fail_publish(src, dst):
        if str(dst).endswith('agents.db'):
            raise OSError('unpublished fixture')
        return rename(src, dst)
    with monkeypatch.context() as mp:
        mp.setattr(os, 'replace', fail_publish)
        with pytest.raises(OSError):
            migrate_if_needed(str(op), str(config), str(tmp_path / 'contexts'))
    history = RevisionStore(op / 'config_revisions.db')
    assert not (op / 'agents.db').exists()
    assert [r.state for r in history.list()] == ['failed']
    migrate_if_needed(str(op), str(config), str(tmp_path / 'contexts'))
    record = history.last_committed('agent:special')
    assert record.actor_type == 'migration'
    assert any(c['path'] == 'is_default' and c['after'] == 1 for c in record.changes)


def test_patch_promotes_without_erasing_sibling_notes(stores, monkeypatch):
    from api import agents as api
    agents, history = stores
    agents.create(display_name='A', prompt='p', provider='local')
    agents.create(display_name='B', prompt='p', provider='local', notes='Keep this note')
    monkeypatch.setattr(api, '_store_for_agent_write', lambda: agents)
    row = api.patch_agent('a', api.AgentPatch(is_active=False, greeting='Updated'))
    assert row['is_active'] == 0 and row['greeting'] == 'Updated'
    assert agents.get_default()['notes'] == 'Keep this note'
    latest = history.last_committed('agent:a')
    assert {c['path'] for c in latest.changes} == {'is_active', 'is_default', 'greeting', 'greeting_owned_at', 'greeting_owned_hash'}
    assert {r.target for r in history.group(latest.rev)} == {'agent:a', 'agent:b'}


def test_opaque_json_is_redacted_and_survives_an_unrelated_undo(stores):
    from services.agent_writes import agent_snapshot, restore_agents
    agents, history = stores
    secret = token_hex()
    original = '{"api_key":"' + secret
    agents.create(display_name='Legacy', prompt='p', provider='local', extra_json=original)
    creation = history.last_committed('agent:legacy')
    assert creation.has_secret_change and secret not in json.dumps(creation.changes)
    before = agent_snapshot('legacy')
    agents.update('legacy', greeting='Hello')
    restore_agents({'legacy': before}, actor=ALICE, summary='Undo greeting', undo_of=history.last_committed('agent:legacy').rev)
    assert agents.get_by_slug('legacy')['extra_json'] == original


def test_sql_edit_observed_before_next_agent_write(stores):
    agents, history = stores
    agents.create(display_name='Sales', provider='local', prompt='Hi')
    with agents.conn:
        agents.conn.execute("UPDATE agents SET greeting='Outside' WHERE slug='sales'")
    agents.update('sales', voice='Nova')
    rows = history.list(target='agent:sales')
    assert [r.actor_type for r in rows] == ['system', 'external', 'system']
    assert rows[1].changes == [{'path':'greeting', 'before':None, 'after':'Outside'}]


def test_agent_json_ignores_formatting_but_journals_type_changes(stores):
    agents, history = stores
    first = agents.create(display_name='Typed', provider='local', prompt='Hi', extra_json='{"count":1}')
    agents.update('typed', extra_json='{ "count": 1 }')
    assert agents.get_by_slug('typed')['updated_at'] == first['updated_at']
    agents.update('typed', extra_json='{"count":true}')
    changes = history.last_committed('agent:typed').changes
    assert changes == [{'path':'extra_json.count', 'before':1, 'after':True}]
    assert len(history.list(target='agent:typed')) == 2


def test_restore_rejects_default_collision_without_changing_either_row(stores):
    from services.agent_writes import agent_snapshot, restore_agents
    agents, history = stores
    agents.create(display_name='A', prompt='p', provider='local')
    wanted = agent_snapshot('a')
    agents.delete('a')
    deletion = history.last_committed('agent:a')
    current = agents.create(display_name='B', prompt='p', provider='local')
    with pytest.raises(ValueError, match='default'):
        restore_agents({'a': wanted}, actor=ALICE, summary='Undo delete', undo_of=deletion.rev)
    assert agents.get_by_slug('a') is None and agents.get_by_slug('b') == current


def test_concurrent_agent_patches_validate_one_complete_routing_state(stores, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from fastapi import HTTPException
    from api import agents as api

    agents, _ = stores
    agents.create(display_name='Routes', provider='local', prompt='Hi', extra_json='{"pipeline":"hybrid"}')
    monkeypatch.setattr(api, '_store_for_agent_write', AgentsStore)
    provider_check = threading.Event()
    other_check = threading.Event()
    validate = api._engine_ok

    def check(provider, extra):
        if not provider:
            provider_check.set()
            other_check.wait(0.2)
        else:
            other_check.set()
        return validate(provider, extra)

    monkeypatch.setattr(api, '_engine_ok', check)
    def edit(fields):
        try:
            api.patch_agent('routes', api.AgentPatch(**fields))
            return 200
        except HTTPException as exc:
            return exc.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        one = pool.submit(edit, {'provider':''})
        assert provider_check.wait(2)
        two = pool.submit(edit, {'extra_json':None})
        assert sorted([one.result(), two.result()]) == [200, 422]
    row = agents.get_by_slug('routes')
    assert validate(row['provider'], row['extra_json'])


def test_refresh_agents_tracks_external_creations_edits_and_deletions(stores):
    from services.agent_writes import observe_agents
    agents, history = stores
    assert observe_agents(history) == []
    with agents.conn:
        agents.conn.execute("INSERT INTO agents(id,slug,display_name,provider,prompt,created_at,updated_at) "
                            "VALUES('external-id','outside','Outside','local','Hi','old','old')")
    new, = observe_agents(history)
    assert history.get(new).actor_type == 'external'
    assert history.get(new).target == 'agent:outside'
    assert observe_agents(history) == []
    with agents.conn:
        agents.conn.execute("UPDATE agents SET voice='New' WHERE slug='outside'")
    edited, = observe_agents(history)
    assert history.get(edited).changes == [{'path':'voice', 'before':None, 'after':'New'}]
    with agents.conn:
        agents.conn.execute("DELETE FROM agents WHERE slug='outside'")
    deleted, = observe_agents(history)
    assert all(c['after'] == {'missing':True} for c in history.get(deleted).changes)
    assert observe_agents(history) == []


def test_refresh_baselines_preexisting_readonly_schema_and_absence(tmp_path, monkeypatch):
    import sqlite3
    import agents_store
    from services.agent_writes import agent_snapshot, observe_agents
    db = tmp_path / 'custom.sqlite'
    monkeypatch.delenv('AGENTS_DB_PATH', raising=False)
    monkeypatch.setattr(agents_store, 'DB_DEFAULT', str(db))
    history = RevisionStore()
    assert agent_snapshot('legacy') == {} and not db.exists()
    with sqlite3.connect(db) as conn:
        conn.execute('CREATE TABLE agents(id TEXT, slug TEXT, greeting TEXT)')
        conn.execute("INSERT INTO agents VALUES ('abc','legacy','Old')")
    assert observe_agents(history) == []
    assert agent_snapshot('legacy') == {'id':'abc', 'slug':'legacy', 'greeting':'Old'}
    with sqlite3.connect(db) as conn:
        assert [r[1] for r in conn.execute('PRAGMA table_info(agents)')] == ['id','slug','greeting']
    db.unlink()
    gone, = observe_agents(history)
    assert history.get(gone).target == 'agent:legacy' and not db.exists()


def test_engine_marker_matches_exact_upgrade_without_claiming_operator_changes(stores, monkeypatch, tmp_path):
    from src.core.legacy_agent_migration import ensure_legacy_contexts_imported
    from services.agent_writes import observe_agents
    agents, history = stores
    private = token_hex()
    extra = json.dumps({'tool_overrides':{'google_calendar':{'selected_calendars':[private]}}})
    agents.create(display_name='One', prompt=private, provider='local', extra_json=extra)
    agents.create(display_name='Other', prompt='other', provider='local')
    observe_agents(history)
    result = ensure_legacy_contexts_imported({}, db_path=agents.db_path)
    assert result['resource_policies_upgraded'] == 1
    marker = (tmp_path / 'agents.db.engine-migrations.jsonl').read_text()
    assert private not in marker and 'Other' not in marker and 'One' not in marker
    fields = json.loads(marker)
    assert fields['count'] == 1 and fields['version'] and fields['operation'] == 'legacy calendar policies'
    with agents.conn:
        agents.conn.execute("UPDATE agents SET greeting='Changed elsewhere' WHERE slug='other'")
    observe_agents(history)
    upgrade = history.last_committed('agent:one')
    assert upgrade.actor_type == 'migration' and upgrade.summary == 'Engine upgrade: legacy calendar policies'
    assert history.last_committed('agent:other').actor_type == 'external'


@pytest.mark.parametrize('damage', ['missing', 'malformed', 'same-row edit'])
def test_uncertain_engine_marker_leaves_change_external(stores, tmp_path, damage):
    from src.core.legacy_agent_migration import ensure_legacy_contexts_imported
    from services.agent_writes import observe_agents
    agents, history = stores
    extra = json.dumps({'tool_overrides':{'google_calendar':{'selected_calendars':['booking']}}})
    agents.create(display_name='One', prompt='one', provider='local', extra_json=extra)
    observe_agents(history)
    ensure_legacy_contexts_imported({}, db_path=agents.db_path)
    marker = tmp_path / 'agents.db.engine-migrations.jsonl'
    if damage == 'missing':
        marker.unlink()
    elif damage == 'malformed':
        marker.write_text('{partial line')
    else:
        with agents.conn:
            agents.conn.execute("UPDATE agents SET greeting='Operator edit' WHERE slug='one'")
    observe_agents(history)
    assert history.last_committed('agent:one').actor_type == 'external'


def test_initial_engine_import_is_baseline_even_with_marker(tmp_path, monkeypatch):
    from src.core.legacy_agent_migration import ensure_legacy_contexts_imported
    from services.agent_writes import observe_agents
    path = tmp_path / 'legacy.db'
    monkeypatch.setenv('AGENTS_DB_PATH', str(path))
    ensure_legacy_contexts_imported({'Seed': {'prompt':'First', 'provider':'local'}}, db_path=str(path))
    marker = json.loads((tmp_path / 'legacy.db.engine-migrations.jsonl').read_text())
    assert marker['operation'] == 'legacy context import' and marker['count'] == 1
    history = RevisionStore()
    assert observe_agents(history) == [] and history.list() == []
    assert history.baseline('agent:seed')


def test_authenticated_agent_history_undo_and_slug_reuse(stores, tmp_path, monkeypatch):
    import auth
    import settings
    from fastapi import Depends, FastAPI
    from fastapi.testclient import TestClient
    from api import agents, changes

    _, history = stores
    monkeypatch.setattr(auth, 'USERS_PATH', str(tmp_path / 'users.json'))
    monkeypatch.setattr(auth, 'SECRET_KEY', token_hex())
    for name in ('CONFIG_PATH','LOCAL_CONFIG_PATH','ENV_PATH'):
        path = tmp_path / name
        path.write_text('providers: {local: {}}\n' if name == 'CONFIG_PATH' else '')
        monkeypatch.setattr(settings, name, str(path))
    password = token_hex()
    auth.save_users({'operator':{'username':'operator', 'hashed_password':auth.get_password_hash(password)}})
    app = FastAPI()
    app.include_router(auth.router, prefix='/api/auth')
    app.include_router(agents.router, prefix='/api', dependencies=[Depends(auth.config_actor_dependency)])
    app.include_router(changes.router, prefix='/api/changes')
    with TestClient(app) as client:
        assert client.get('/api/changes').status_code == 401
        token = client.post('/api/auth/login', data={'username':'operator','password':password}).json()['access_token']
        client.headers['Authorization'] = 'Bearer ' + token
        spec = {'display_name':'A', 'provider':'local', 'prompt':'Hi'}
        first = client.post('/api/agents', json=spec).json()
        assert client.post('/api/agents', json={**spec,'display_name':'B'}).status_code == 201
        assert client.patch('/api/agents/a', json={'greeting':'New'}).status_code == 200
        update = history.last_committed('agent:a')
        assert update.actor_id == 'operator'
        assert client.patch('/api/agents/a', json={'voice':'Other'}).status_code == 200
        undone = client.post(f'/api/changes/{update.rev}/undo')
        assert undone.status_code == 200 and undone.json()['ok']
        assert client.get('/api/agents/a').json()['voice'] == 'Other'
        assert client.get('/api/agents/a').json()['greeting'] is None
        assert client.delete('/api/agents/a').status_code == 204
        removed = history.last_committed('agent:a')
        assert len(history.group(removed.rev)) == 2
        assert client.post(f'/api/changes/{removed.rev}/undo').status_code == 200
        assert client.get('/api/agents/a').json()['id'] == first['id']
        assert client.get('/api/agents/a').json()['is_default']
        assert client.get('/api/agents/b').json()['is_default'] == 0
        assert client.delete('/api/agents/a').status_code == 204
        new = client.post('/api/agents', json={**spec, 'greeting':'New'}).json()
        assert new['id'] != first['id']
        assert client.post(f'/api/changes/{update.rev}/undo').status_code == 409
        assert client.get('/api/agents/a').json()['greeting'] == 'New'


def test_agent_undo_checks_combined_provider_and_pipeline(stores):
    from services.config_writers import undo
    agents, history = stores
    agents.create(display_name='Mixed', prompt='p', provider='local')
    agents.update('mixed', extra_json='{"pipeline":"hybrid"}')
    pipeline = history.last_committed('agent:mixed')
    agents.update('mixed', provider='')
    result = undo(pipeline.rev, actor=ALICE)
    assert not result.ok
    assert json.loads(agents.get_by_slug('mixed')['extra_json']) == {'pipeline':'hybrid'}


def test_restore_rechecks_reader_hash_after_independent_sqlite_write(stores):
    from services.agent_writes import agent_snapshot, restore_agents, snapshot_hash
    agents, history = stores
    agents.create(display_name='A', provider='local', prompt='Hi')
    snapshot = agent_snapshot('a')
    digest = snapshot_hash(snapshot)
    desired = {**snapshot, 'prompt':'Earlier'}
    with agents.conn:
        agents.conn.execute("UPDATE agents SET voice='Outside' WHERE slug='a'")
    rev = history.last_committed('agent:a').rev
    with pytest.raises(ValueError, match='changed'):
        restore_agents({'a':desired}, actor=ALICE, summary='Undo', undo_of=rev,
                       expected_hashes={'a':digest})
    assert agents.get_by_slug('a')['prompt'] == 'Hi'
    assert agents.get_by_slug('a')['voice'] == 'Outside'


def test_agent_scan_after_nullable_schema_upgrade_preserves_actual_external_edit(tmp_path, monkeypatch):
    import sqlite3
    from services.agent_writes import observe_agents
    path = tmp_path / "agents.db"
    monkeypatch.setenv("AGENTS_DB_PATH", str(path))
    with AgentsStore() as agents:
        agents._create(display_name="Field agent", provider="local", prompt="v1")
        agents.conn.commit()
    with sqlite3.connect(path) as db:
        db.execute("ALTER TABLE agents DROP COLUMN avatar_image")
        db.execute("ALTER TABLE agents DROP COLUMN hangup_policy_json")
    journal = RevisionStore()
    assert observe_agents(journal) == []
    with sqlite3.connect(path) as db:
        assert "avatar_image" in {r[1] for r in db.execute("PRAGMA table_info(agents)")}
    with AgentsStore():
        pass
    assert observe_agents(journal) == []
    assert journal.list() == []
    with sqlite3.connect(path) as db:
        db.execute("UPDATE agents SET prompt='v2' WHERE slug='field_agent'")
    rev, = observe_agents(journal)
    assert journal.get(rev).changes == [dict(path="prompt", before="v1", after="v2")]


@pytest.mark.parametrize("operator_edit", [False, True])
def test_old_agent_baseline_omits_only_new_nullable_defaults(stores, operator_edit):
    from services.agent_writes import agent_snapshot, observe_agents, snapshot_hash
    from services.config_state import observe
    from services.config_writers import writer_lock
    agents, journal = stores
    agents._create(display_name="Existing", provider="local", prompt="v1")
    agents.conn.commit()
    old = agent_snapshot("existing")
    del old["avatar_image"], old["hangup_policy_json"]
    with writer_lock(journal):
        observe(journal, "agent:existing", old, snapshot_hash(old))
        journal.finish_agent_observation()
    if operator_edit:
        with agents.conn:
            agents.conn.execute("UPDATE agents SET prompt='v2',avatar_image='new' WHERE slug='existing'")
    revisions = observe_agents(journal)
    assert observe_agents(journal) == []
    if operator_edit:
        rev, = revisions
        assert journal.get(rev).changes == [
            dict(path="avatar_image", before={"missing": True}, after="new"),
            dict(path="prompt", before="v1", after="v2")]
    else:
        assert not revisions and not journal.list()


@pytest.mark.parametrize("stage", ["open", "observe", "checkpoint"])
def test_history_failure_does_not_discard_or_replay_agent_change(stores, monkeypatch, stage):
    from services import config_state, config_writers
    agents, history = stores
    def unavailable(*args, **kwargs):
        raise OSError("synthetic journal outage")
    if stage == "open":
        monkeypatch.setattr(RevisionStore, "__init__", unavailable)
    elif stage == "observe":
        monkeypatch.setattr(config_state, "observe", unavailable)
    else:
        monkeypatch.setattr(RevisionStore, "begin", unavailable)
    row = agents.create(display_name="Continuity", provider="local", prompt="Hello")
    assert agents.get_by_slug("continuity")["id"] == row["id"]
    assert len(agents.list_all()) == 1 and config_writers.history_incomplete(history.path)


def test_new_engine_markers_contain_only_content_free_fields_and_never_create_a_key(tmp_path):
    from src.core.legacy_agent_migration import ensure_legacy_contexts_imported
    path=tmp_path/'engine.db'
    ensure_legacy_contexts_imported({'Desk':{'prompt':'fixture','provider':'local'}},db_path=str(path))
    line=json.loads(Path(str(path)+'.engine-migrations.jsonl').read_text())
    assert set(line)=={'time','version','operation','count'}
    assert not (tmp_path/'revision-state.key').exists()


@pytest.mark.parametrize('legacy_signed', [False,True])
def test_same_count_concurrent_policy_edit_does_not_win_migration_attribution(stores,legacy_signed):
    from src.core import agent_revision_marker as marker
    from src.core.legacy_agent_migration import ensure_legacy_contexts_imported
    from src.core.revision_privacy import receipt_digest
    from services.agent_writes import observe_agents
    agents,history=stores
    extra={'tool_overrides':{'google_calendar':{'selected_calendars':['bound']}}}
    agents.create(display_name='Desk',provider='local',prompt='fixture',extra_json=json.dumps(extra))
    observe_agents(history)
    before=marker.digest(marker.row_document(agents.get_by_slug('desk')))
    ensure_legacy_contexts_imported({},db_path=agents.db_path)
    after=marker.digest(marker.row_document(agents.get_by_slug('desk')))
    path=Path(agents.db_path+'.engine-migrations.jsonl')
    line=json.loads(path.read_text())
    if legacy_signed:
        line['checksum']=receipt_digest(history.privacy_key,[(before,after)])
        path.write_text(json.dumps(line)+'\n')
    with agents.conn:
        agents.conn.execute("UPDATE agents SET tool_configs_json=? WHERE slug='desk'", (json.dumps({
            'google_calendar':{'calendar_policy':'selected','calendar_keys':['operator-selected']}}),))
    observe_agents(history)
    assert history.last_committed('agent:desk').actor_type=='external'


def test_old_signed_marker_matches_private_journal_key_after_directory_move(stores,tmp_path):
    from src.core import agent_revision_marker as marker
    from src.core.revision_privacy import receipt_digest
    from src.core.legacy_agent_migration import ensure_legacy_contexts_imported
    from services.agent_writes import observe_agents
    agents, _ = stores
    private=tmp_path/'private'/'journal.db'
    history=RevisionStore(private)
    extra={'tool_overrides':{'google_calendar':{'selected_calendars':['fixture']}}}
    agents._create(display_name='A',provider='local',prompt='fixture',extra_json=json.dumps(extra))
    agents.conn.commit()
    observe_agents(history)
    before=marker.digest(marker.row_document(agents.get_by_slug('a')))
    ensure_legacy_contexts_imported({},db_path=agents.db_path)
    after=marker.digest(marker.row_document(agents.get_by_slug('a')))
    marker_path=Path(agents.db_path+'.engine-migrations.jsonl')
    line=json.loads(marker_path.read_text())
    line['checksum']=receipt_digest(history.privacy_key,[(before,after)])
    marker_path.write_text(json.dumps(line)+'\n')
    observe_agents(history)
    assert history.last_committed('agent:a').actor_type=='migration'


@pytest.mark.parametrize('operator_edit', [False,True])
def test_plain_import_after_empty_baseline_matches_retained_yaml_and_full_row(tmp_path,monkeypatch,operator_edit):
    import settings
    from src.core.legacy_agent_migration import ensure_legacy_contexts_imported
    from services.agent_writes import observe_agents
    path=tmp_path/'agents.db'
    monkeypatch.setenv('AGENTS_DB_PATH',str(path))
    base=tmp_path/'ai-agent.yaml'
    monkeypatch.setattr(settings,'CONFIG_PATH',str(base))
    docs={'Desk':{'prompt':'Original','provider':'local'}}
    base.write_text(json.dumps({'contexts':docs}))
    journal=RevisionStore(tmp_path/'private'/'history.db')
    observe_agents(journal)
    ensure_legacy_contexts_imported(docs,db_path=str(path))
    if operator_edit:
        import sqlite3
        with sqlite3.connect(path) as db:
            db.execute("UPDATE agents SET prompt='Edited'")
    observe_agents(journal)
    assert journal.last_committed('agent:desk').actor_type == ('external' if operator_edit else 'migration')


def test_reader_treats_a_store_created_without_schema_yet_as_empty(tmp_path):
    import sqlite3
    from services.agent_writes import _agent_reader
    path = tmp_path / "agents.db"
    sqlite3.connect(path).close()  # the file exists before the creator commits its schema
    with _agent_reader(path) as db:
        assert db is None
