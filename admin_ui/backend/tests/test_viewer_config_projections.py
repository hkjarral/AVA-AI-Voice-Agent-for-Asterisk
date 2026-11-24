"""Public operator views are allowlisted even when an upstream supplies free text."""
import asyncio
from unittest.mock import AsyncMock

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from api import agents, changes, live_status, system
from services.principal import Principal, get_principal
from services.revisions import Actor, RevisionStore

NOTE = 'unrelated synthetic private note'
VIEWER = Principal('user','viewer','viewer',frozenset({'config.read'}),False)


def client(router,prefix):
    app = FastAPI()
    app.include_router(router, prefix=prefix)
    app.dependency_overrides[get_principal] = lambda: VIEWER
    # Other tests reload auth; use the dependency actually installed on this router.
    for dependency in router.dependencies:
        if dependency.dependency.__name__ == "config_actor_dependency":
            app.dependency_overrides[dependency.dependency] = lambda: None
    return TestClient(app)


def test_agent_viewer_list_and_detail_are_read_only_and_omit_free_text(tmp_path, monkeypatch):
    from agents_store import AgentsStore
    path = tmp_path / 'agents.db'
    monkeypatch.setenv('AGENTS_DB_PATH',str(path))
    api = client(agents.router,'/api')
    assert api.get('/api/agents').json() == []
    assert not path.exists()
    with AgentsStore(str(path)) as store:
        store.create(slug='desk',display_name='Front Desk',notes=NOTE,prompt=NOTE,provider='local')
    for url in ('/api/agents','/api/agents/desk'):
        response = api.get(url)
        assert response.status_code == 200
        assert NOTE not in response.text and 'prompt' not in response.text
        assert 'desk' in response.text


def test_revision_viewer_reads_old_values_only_as_change_markers(tmp_path,monkeypatch):
    path=tmp_path/'journal'
    monkeypatch.setenv('CONFIG_REVISIONS_DB_PATH',str(path))
    monkeypatch.setattr(changes,'RevisionStore',lambda **kwargs: RevisionStore(path,**kwargs))
    monkeypatch.setattr(changes,'_refresh', lambda: pytest.fail('viewer must not reconcile files'))
    db=RevisionStore(path)
    rev=db.begin(target='yaml',actor=Actor('person-private','user'),changes=[{'path':'prompt','before':None,'after':NOTE}],
                 inverse=[],base_hash='old',new_hash='new',has_secret_change=False,summary=NOTE)
    db.commit(rev)
    api=client(changes.router,'/api/changes')
    for url in ('/api/changes',f'/api/changes/{rev}'):
        response=api.get(url)
        assert response.status_code==200
        assert NOTE not in response.text and 'person-private' not in response.text
        assert response.json().get('rev',rev)==rev


def test_status_and_engine_health_are_projected_before_response(monkeypatch):
    snapshot={'summary':{'state':'ready'},'components':{'ai_engine':{'state':'ready','details':{'prompt':NOTE}}, NOTE:{'state':'ready'}},'event_id':5}
    monkeypatch.setattr(live_status,'_ensure_probe_loop',lambda:None)
    monkeypatch.setattr(live_status.status_hub,'snapshot',AsyncMock(return_value=snapshot))
    monkeypatch.setattr(live_status,'refresh_live_status',AsyncMock(return_value=snapshot))
    result=client(live_status.router,'/api/system').get('/api/system/live-status')
    assert result.status_code == 200 and NOTE not in result.text
    assert result.json()['components']=={'ai_engine':{'state':'ready'}}
    monkeypatch.setattr(system,'get_system_health',AsyncMock(return_value={'ai_engine':{'status':'connected','probe':NOTE}}))
    result=client(system.router,'/api/system').get('/api/system/health')
    assert result.json()=={'ai_engine':{'status':'connected'}}


@pytest.mark.asyncio
async def test_stream_snapshot_uses_same_projection(monkeypatch):
    from starlette.requests import Request
    monkeypatch.setattr(live_status,'_ensure_probe_loop',lambda:None)
    q=asyncio.Queue()
    await q.put({'event':'snapshot','id':4,'data':{'event_id':4,'components':{'sessions':{'state':'ready','details':NOTE}}}})
    monkeypatch.setattr(live_status.status_hub,'subscribe',AsyncMock(return_value=q))
    req=Request({'type':'http','headers':[]})
    monkeypatch.setattr(req,'is_disconnected',AsyncMock(return_value=False))
    response=await live_status.stream_live_status(req,VIEWER)
    try:
        event=await anext(response.body_iterator)
        assert 'sessions' in event and NOTE not in event
    finally:
        await response.body_iterator.aclose()
