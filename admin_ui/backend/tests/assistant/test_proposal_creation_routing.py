"""Every routing consequence of creating an agent is reviewed and transaction-bound."""
import sqlite3

import pytest
from services.principal import Principal

ADMIN = Principal('user','account-fixture','Reviewer',frozenset({'config.read','config.approve'}),True)


@pytest.fixture
def install(tmp_path,monkeypatch):
    import settings
    from assistant.tools import propose
    monkeypatch.setenv('AAVA_ADMIN_STATE_DIR',str(tmp_path))
    path = tmp_path/'agents.db'
    monkeypatch.setenv('AGENTS_DB_PATH',str(path))
    for name,filename in [('CONFIG_PATH','base.yaml'),('LOCAL_CONFIG_PATH','local.yaml'),('ENV_PATH','.env')]:
        monkeypatch.setattr(settings,name,str(tmp_path/filename))
    (tmp_path/'base.yaml').write_text('pipelines:\n  studio: {}\n')
    (tmp_path/'local.yaml').write_text('{}\n')
    monkeypatch.setattr(propose,'require_qualified_model',lambda: None)
    return path


def draft():
    from assistant.tools.propose import _create
    from assistant import proposals
    result = _create(ADMIN,'agent_create','agent:desk',{'display_name':'Desk','engine':'studio'},
                     {'display_name':'Name the desk.','engine':'Use this pipeline.'},'Create Desk')
    return proposals.get(result['proposal_id'])


def regular(slug='other', active=True):
    from agents_store import AgentsStore
    with AgentsStore() as store:
        return store.create(display_name=slug,slug=slug,provider='local',prompt='',is_active=int(active))


@pytest.mark.parametrize(('previous','default'), [(None,True),('active',False),('inactive',True)])
def test_hashed_route_flags_match_ordinary_create_and_physical_result(install,previous,default):
    from assistant.proposal_apply import apply_bound
    from assistant.proposals import _hash
    if previous:
        regular(active=previous=='active')
    item = draft()
    flags = {c['path']:c for c in item['changes'] if c['path'] in {'is_active','is_default'}}
    assert flags == {p:{'path':p,'before':{'missing':True},'after':v} for p,v in {'is_active':True,'is_default':default}.items()}
    assert all(item['reasons'][p] for p in flags)
    assert item['content_hash'] == _hash(item['kind'],item['target'],item['base_rev'],item['changes'])
    apply_bound(item,ADMIN)
    with sqlite3.connect(install) as db:
        assert db.execute("SELECT is_active,is_default FROM agents WHERE slug='desk'").fetchone() == (1,int(default))


@pytest.mark.parametrize('was_default',[True,False])
def test_change_to_other_agent_after_prepare_is_caught_inside_create_transaction(install,was_default,monkeypatch):
    from agents_store import AgentsStore
    from assistant.proposal_apply import apply_bound
    from services import agent_writes
    from services.revisions import RevisionStore
    if not was_default:
        regular()
    item = draft()
    execute = agent_writes.store_operation
    def competing_writer(store,op,slug,fields,**kwargs):
        # A separate committed operator edit at the last possible seam.
        monkeypatch.setattr(agent_writes,'store_operation',execute)
        if was_default:
            regular()
        else:
            with AgentsStore() as other:
                other.set_active('other',False)
        guard = kwargs.get('precondition')
        def observed_guard():
            assert store.conn.in_transaction
            return guard()
        return execute(store,op,slug,fields,**{**kwargs,'precondition':observed_guard})
    monkeypatch.setattr(agent_writes,'store_operation',competing_writer)
    from services.agent_writes import ProposalTargetChanged
    with pytest.raises(ProposalTargetChanged):
        apply_bound(item,ADMIN)
    with AgentsStore() as store:
        assert store.get_by_slug('desk') is None
    assert not [r for r in RevisionStore().list() if r.group_id == item['id']]


def test_revision_rejects_missing_or_forged_routing_fields(install):
    from assistant import proposals
    item = draft()
    for bad in ([c for c in item['changes'] if c['path']!='is_default'],
                [{**c,'after':False} if c['path']=='is_default' else c for c in item['changes']]):
        with pytest.raises(ValueError):
            proposals.revise(item['id'],bad,{c['path']:'A suggested edit.' for c in bad},by=ADMIN)
    assert proposals.get(item['id']) == item


def test_real_session_approval_stales_when_another_agent_takes_the_first_slot(install):
    from fastapi import Depends, FastAPI
    from fastapi.testclient import TestClient
    from api.proposals import router
    from services.route_policy import enforce, get_principal

    item = draft()
    regular()
    app = FastAPI(dependencies=[Depends(enforce)])
    app.include_router(router,prefix='/api')
    app.dependency_overrides[get_principal] = lambda: ADMIN
    path = '/api/assistant/proposals/' + item['id']
    with TestClient(app) as client:
        response=client.post(path+'/approve',json={k:item[k] for k in ('version','content_hash')})
        assert response.status_code == 409 and response.json()['detail'] == 'superseded'
        assert client.get(path).json()['state'] == 'superseded'
    with sqlite3.connect(install) as db:
        assert db.execute('SELECT slug,is_default FROM agents').fetchall() == [('other',1)]


def test_builder_service_refuses_a_create_that_would_repair_another_row(install):
    from assistant.proposal_apply import prepare
    regular()
    with sqlite3.connect(install) as db:
        db.execute('UPDATE agents SET is_default=0')
    with pytest.raises(ValueError,match='agent_routing_needs_repair'):
        prepare('agent_create','agent:desk',{'display_name':'Desk','engine':'studio'})
    with sqlite3.connect(install) as db:
        assert db.execute('SELECT slug,is_default FROM agents').fetchall() == [('other',0)]
