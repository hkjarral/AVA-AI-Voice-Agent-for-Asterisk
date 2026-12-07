"""Current browser compatibility and authorization; deferred harness contracts live under qualification/browser_parity."""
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
