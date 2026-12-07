from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

import auth
from api import changes
from services.revisions import Actor, RevisionStore


@pytest.fixture()
def history(tmp_path, monkeypatch):
    store = RevisionStore(tmp_path / 'revisions.db')
    monkeypatch.setattr(changes, 'RevisionStore', lambda: store)
    monkeypatch.setattr(changes, '_refresh', lambda: None)
    app = FastAPI()
    app.include_router(changes.router, prefix='/api/changes')
    return store, app, TestClient(app)


def add(store, *, target='yaml', state='committed', entries=None, actor='user', group=None):
    delta = [{'path': 'llm.greeting', 'before': 'Hello', 'after': 'Good morning'}] if entries is None else entries
    inverse = [{**c, 'before': c['after'], 'after': c['before']} for c in delta]
    rev = store.begin(target=target, actor=Actor('fixture',actor), changes=delta, inverse=inverse,
                      has_secret_change=any(c['after'] == {'secret': True} for c in delta),
                      summary='Edited setup', base_hash='synthetic-private-base', new_hash='synthetic-private-new',
                      group_id=group)
    if state == 'committed': store.commit(rev)
    if state == 'failed': store.fail(rev,'fixture reason')
    return rev


@pytest.fixture(autouse=True)
def isolated_signing_key_and_user(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, 'SECRET_KEY', 'history-route-fixture-signing-key')
    monkeypatch.setattr(auth, 'USERS_PATH', str(tmp_path / 'users.json'))
    auth.save_users({'alice': {'username': 'alice', 'hashed_password': 'unused'}})


def authorize(client):
    token = auth.create_access_token({'sub': 'alice'})
    client.headers['Authorization'] = f'Bearer {token}'


def test_routes_require_auth_and_use_signed_in_actor(history, monkeypatch):
    store, app, client = history
    rev = add(store)
    for reply in (client.get('/api/changes'),client.get(f'/api/changes/{rev}'),client.post(f'/api/changes/{rev}/undo')):
        assert reply.status_code == 401
    authorize(client)
    observed = []
    def undo(number, *, actor):
        observed.append((number,actor))
        return SimpleNamespace(ok=True,new_rev=rev+1,conflicts=[],reason=None)
    monkeypatch.setattr(changes,'_undo',undo)
    result = client.post(f'/api/changes/{rev}/undo')
    assert result.json() == {'ok':True,'new_rev':rev+1,'conflicts':[],'reason':None}
    assert observed == [(rev,Actor('alice','user','recovery'))]
    assert client.get('/api/changes/999').status_code == 404
    assert client.post('/api/changes/999/undo').status_code == 404


def test_list_pages_and_detail_have_only_public_fields(history):
    store, app, client = history
    authorize(client)
    old=add(store); group='synthetic-private-group'; public=add(store,group=group)
    private=add(store,target='env',group=group,entries=[{'path':'API_KEY','before':{'missing':True},'after':{'secret':True}}])
    response = client.get('/api/changes?limit=2')
    assert response.status_code == 200
    body=response.json()
    assert [r['rev'] for r in body['revisions']]==[private,public] and body['next_before']==public
    assert [r['rev'] for r in client.get(f'/api/changes?before={public}').json()['revisions']]==[old]
    assert [r['rev'] for r in client.get('/api/changes?target=env&state=committed').json()['revisions']]==[private]
    assert 'changes' not in body['revisions'][0] and 'synthetic-private' not in response.text
    detail=client.get(f'/api/changes/{public}')
    assert [r['rev'] for r in detail.json()['group']]==[public,private]
    assert 'secret' in detail.json()['undo_blocked_reason'].lower()
    assert all(k not in detail.json() for k in ('inverse','base_hash','new_hash','apply_plan','fail_reason'))
    assert 'synthetic-private' not in detail.text
    assert client.post(f'/api/changes/{public}/undo').status_code == 409


@pytest.mark.parametrize('settings', [{'state':'pending'},{'state':'failed'},{'actor':'external'},{'entries':[]},
                                    {'entries':[{'path':'public','before':'same','after':'same'}]}])
def test_non_reversible_rows_explain_refusal(history, settings):
    store, app, client=history
    authorize(client); rev=add(store,**settings)
    assert client.get(f'/api/changes/{rev}').json()['undo_blocked_reason']
    response=client.post(f'/api/changes/{rev}/undo')
    assert response.status_code==409 and not response.json()['ok'] and response.json()['reason']


def test_conflict_reports_attribution_and_filters_private_data(history, monkeypatch):
    store, app, client=history
    authorize(client); rev=add(store)
    def undo(*args,**kwargs):
        return SimpleNamespace(ok=False,new_rev=None,reason='private internal diagnostic',conflicts=[
            {'path':'API_KEY','target':'env','expected':'private-old','current':'private-new',
             'actor_id':'bob','ts':'2026-11-24T12:10:00+00:00','rev':7,'inverse':['private']}])
    monkeypatch.setattr(changes,'_undo',undo)
    response=client.post(f'/api/changes/{rev}/undo')
    assert response.status_code==409 and 'private' not in response.text
    detail=response.json()['conflicts'][0]
    assert detail['actor_id']=='bob' and detail['rev']==7 and detail['ts']
    assert detail['current']=={'secret':True} and detail['expected']=={'secret':True}


def test_signed_in_route_restores_real_file_and_links_new_revision(tmp_path, monkeypatch):
    import settings
    from services.config_writers import write_yaml

    monkeypatch.setenv('AGENTS_DB_PATH', str(tmp_path / 'agents.db'))
    for attr, filename in [('CONFIG_PATH','base.yaml'), ('LOCAL_CONFIG_PATH','local.yaml'), ('ENV_PATH','.env')]:
        monkeypatch.setattr(settings, attr, str(tmp_path / filename))
    local = tmp_path / 'local.yaml'
    local.write_text('greeting: Hello\n')
    original = write_yaml('greeting: Welcome\n', actor=Actor('editor', 'user'), summary='Greeting')
    app = FastAPI()
    app.include_router(changes.router, prefix='/api/changes')
    with TestClient(app) as client:
        authorize(client)
        listing = client.get('/api/changes')
        assert listing.status_code == 200 and original in [r['rev'] for r in listing.json()['revisions']]
        reply = client.post(f'/api/changes/{original}/undo')
        assert reply.status_code == 200 and reply.json()['ok']
        detail = client.get(f"/api/changes/{reply.json()['new_rev']}").json()
    assert detail['undo_of'] == original and detail['actor_id'] == 'alice'
    assert local.read_text() == 'greeting: Hello\n'


def test_current_env_alias_masks_older_detail_and_blocks_undo(history, monkeypatch):
    from api import config

    monkeypatch.setattr(config, '_credential_env_references', lambda: {'WORKSPACE_ALIAS'})
    store, app, client = history
    authorize(client)
    rev = add(store, target='env', entries=[{'path':'WORKSPACE_ALIAS','before':'private-old','after':'private-new'}])
    response = client.get(f'/api/changes/{rev}')
    assert response.status_code == 200 and 'private-' not in response.text
    assert response.json()['changes'][0]['after'] == {'secret': True}
    assert client.post(f'/api/changes/{rev}/undo').status_code == 409


@pytest.mark.parametrize('reason, public', [
    ('This environment binding cannot be restored exactly. Edit it manually.', True),
    ('The agent identity changed after this revision.', True),
    ('unexpected private diagnostic', False),
])
def test_no_conflict_refusal_uses_only_approved_public_reasons(history, monkeypatch, reason, public):
    store, _, client = history
    authorize(client)
    rev = add(store)
    monkeypatch.setattr(changes, '_undo', lambda *args, **kwargs:
                        SimpleNamespace(ok=False, new_rev=None, conflicts=[], reason=reason))
    response = client.post(f'/api/changes/{rev}/undo')
    assert response.status_code == 409
    assert (response.json()['reason'] == reason) is public
    assert 'private diagnostic' not in response.text


def test_migration_blocks_service_and_group_undo_with_operator_reason(history, monkeypatch):
    from services import config_undo
    store, _, client = history
    monkeypatch.setattr(config_undo, "RevisionStore", lambda: store)
    migration = add(store, actor="migration", target="agent:imported", group="import")
    sibling = add(store, target="yaml", group="import")
    authorize(client)
    for rev in (sibling, migration):
        service = config_undo.undo_revision(rev, Actor("alice", "user"))
        assert not service.ok and "migration" in service.reason.lower()
        assert "migration" in client.get(f"/api/changes/{rev}").json()["undo_blocked_reason"].lower()
        response = client.post(f"/api/changes/{rev}/undo")
        assert response.status_code == 409 and "migration" in response.json()["reason"].lower()


def test_failed_import_collapses_with_safe_file_states_and_pagination(history):
    store, _, client = history
    authorize(client)
    original = add(store)
    members = [store.begin(target=t, actor=Actor("operator","user"), group_id="backup-1",
                           summary="Backup imported", changes=[], inverse=[], has_secret_change=False,
                           base_hash="before", new_hash="after") for t in ("yaml", "env")]
    store.finish_import_group("backup-1", {"yaml":"restored", "env":"unchanged"})
    page = client.get("/api/changes?limit=1").json()
    assert [r["rev"] for r in page["revisions"]] == [members[-1]]
    assert client.get(f"/api/changes?before={page['next_before']}").json()["revisions"][0]["rev"] == original
    detail = client.get(f"/api/changes/{members[-1]}").json()
    assert {r["target"]:r["file_state"] for r in detail["group"]} == {"yaml":"restored","env":"unchanged"}
    assert "earlier backup" in detail["undo_blocked_reason"]
