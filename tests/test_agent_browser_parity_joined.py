"""Browser parity red regressions on existing routes, with real session/JWT and Core state."""
import json
from pathlib import Path
import sys

import pytest
sys.path.insert(0,str(Path(__file__).resolve().parent))
from test_request_safety_journey import joined,flow,people,signed,ready
from admin_ui.backend.tests.chat.test_apply import draft


@pytest.fixture
def browser_site(joined,draft,tmp_path,monkeypatch):
    from fastapi import FastAPI,Depends
    from fastapi.testclient import TestClient
    from api import assistant as routes,proposals as proposal_routes
    from assistant import runtime,settings as model_settings
    from assistant.limits import AskLimits
    from services import agent_routing
    from services.route_policy import enforce
    settings=lambda **kwargs:{'enabled':True,'provider':'fixture','model':'synthetic'}
    monkeypatch.setattr(runtime,'settings',settings)
    monkeypatch.setattr(model_settings,'settings',settings)
    monkeypatch.setattr(runtime,'AskLimits',lambda:AskLimits(tmp_path/'browser-asks.db',per_user=100))
    model_requests=[]
    async def complete(wire):
        from src.core.assistant_model import _validate
        from services.agent_request_safety import CLASSIFIER_PROMPT
        _validate(wire);model_requests.append(wire)
        classifier=wire['messages'][0]['content']==CLASSIFIER_PROMPT
        return {'provider':'fixture','model':'synthetic','model_binding':'f'*64,
                'message':{'role':'assistant','content':'{"intent":"read"}' if classifier else 'I am AVA.','tool_calls':[]}}
    monkeypatch.setattr(runtime,'_complete',complete)
    assert agent_routing.available(joined[1])
    app=FastAPI(dependencies=[Depends(enforce)])
    app.include_router(routes.ask_router)
    app.include_router(proposal_routes.router,prefix='/api')
    with TestClient(app) as client:
        yield joined,draft,client,model_requests,{}


def headers(site,person=None,request_id=None):
    import auth
    person=person or site[0][1]
    account=site[0][0].get(person.on_behalf_of.id)
    if account.id not in site[4]:
        site[4][account.id]=auth.create_access_token({'sub':'u:'+account.id,'tv':account.token_version,'ag':account.session_generation})
    token=site[4][account.id]
    result={'Authorization':'Bearer '+token}
    if request_id: result['Idempotency-Key']=request_id
    return result


def ask(site,request_id=None):
    return site[2].post('/api/assistant/ask',headers=headers(site,request_id=request_id),json={'question':'Who are you?'})


def test_eligible_named_browser_ask_uses_real_signed_harness(browser_site):
    site=browser_site
    response=ask(site)
    assert response.status_code==200,response.text
    assert 'AVA' in response.json()['text']
    # Similar fallback prose is not proof: the real signed harness must receive a turn.
    assert len(site[0][3].turns)==1
    local_events=[r[0] for r in site[0][8]._db.execute('SELECT kind FROM events')]
    assert 'request_intent' in local_events and 'assistant' in local_events


def test_browser_request_identity_is_durable_and_retries_do_not_repeat_model_work(browser_site):
    from services import agent_store
    site=browser_site
    first=ask(site,'browser-synthetic-request-1')
    assert first.status_code==200,first.text
    requests=len(site[3])
    again=ask(site,'browser-synthetic-request-1')
    assert again.status_code==200,again.text
    assert again.json()['text']==first.json()['text']
    assert len(site[3])==requests  # Explicit transport retry, not a second operator question.
    assert agent_store.read('SELECT count(*) FROM agent_turns')[0][0]==1


def test_uncertain_harness_handoff_never_runs_browser_fallback(browser_site,monkeypatch):
    from services import agent_client,agent_store
    site=browser_site
    accepted=[]
    async def uncertain(path,payload):
        if path=='/turn':
            accepted.append(payload)
            raise agent_client.AgentUnavailable('synthetic accepted handoff lost its response')
        return await site[0][3].post(path,payload)
    monkeypatch.setattr(agent_client,'post',uncertain)
    response=ask(site,'browser-synthetic-uncertain-1')
    assert 1<=len(accepted)<=2  # Existing transport permits one retry of the same admitted turn.
    turn_ids={payload['turn_id'] for payload in accepted}
    assert len(turn_ids)==1
    assert {row[0] for row in agent_store.read('SELECT turn_id FROM agent_turns')}==turn_ids
    assert not site[3]  # No second inference through runtime.ask after unknown acceptance.
    assert agent_store.read('SELECT count(*) FROM agent_turns')[0][0]==1
    assert response.status_code in {200,202,503}
    assert 'I am AVA.' not in response.text


def test_optional_package_off_keeps_existing_authenticated_core_answer(browser_site,monkeypatch):
    from services import agent_client
    site=browser_site
    monkeypatch.setattr(agent_client,'configured',lambda:False)
    response=ask(site)
    assert response.status_code==200 and response.json()['text']=='I am AVA.'
    assert not site[0][3].turns and len(site[3])==1


def test_existing_browser_proposal_approval_rejects_other_account_without_grant(browser_site,people):
    from assistant import proposals
    from agents_store import AgentsStore
    site=browser_site
    _,_,bound=site[1]
    viewer=people[1][2]
    response=site[2].post('/api/assistant/proposals/'+bound['id']+'/approve',headers=headers(site,viewer),
        json={'version':bound['version'],'content_hash':bound['hash']})
    assert response.status_code==403,response.text
    assert proposals.get(bound['id'])['state']=='pending'
    with AgentsStore() as agents: assert agents.get_by_slug('desk')['greeting']=='Welcome'
