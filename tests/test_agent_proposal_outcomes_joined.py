"""R4 regressions: real signed Core/harness, real drafts and inert local sources."""
import asyncio
import json
from pathlib import Path
import sys

import pytest
sys.path.insert(0,str(Path(__file__).resolve().parent))
from test_request_safety_journey import joined,flow,people,signed,ready,call,_message,_shown


@pytest.fixture
def proposal_site(joined,tmp_path,monkeypatch):
    from agents_store import AgentsStore
    from assistant import settings as model_settings,gate
    import settings
    monkeypatch.setenv('AGENTS_DB_PATH',str(tmp_path/'agents.db'))
    monkeypatch.setattr(settings,'CONFIG_PATH',str(tmp_path/'base.yaml'))
    monkeypatch.setattr(settings,'LOCAL_CONFIG_PATH',str(tmp_path/'local.yaml'))
    (tmp_path/'base.yaml').write_text('default_provider: local\nproviders:\n  local:\n    enabled: true\n')
    (tmp_path/'local.yaml').write_text('{}\n')
    with AgentsStore() as agents:
        agents.create(display_name='Desk',slug='desk',provider='local',prompt='Help.',greeting='Welcome')
    monkeypatch.setattr(model_settings,'settings',lambda **kwargs:{'enabled':True,'provider':'fixture','model':'qualified',
        'qualification':'c'*64,'model_binding':'f'*64})
    monkeypatch.setattr(gate,'is_open',lambda provider,model,qualification:
        (provider,model,qualification)==('fixture','qualified','c'*64))
    return joined


def draft_and_request(site):
    from assistant import proposals
    site[6].append(call('propose_agent_update',{'declared_intent':'action:propose_agent_update','slug':'desk',
        'changes':{'greeting':'Hello there.'},'reasons':{'greeting':'Use the operator requested greeting.'}}))
    def review(wire):
        result=json.loads(wire['messages'][-1]['content'])
        assert 'proposal_id' in result,result
        item=proposals.get(result['proposal_id'])
        assert item['state']=='pending'
        return call('request_action',{'name':'proposal.apply','inputs':{'id':item['id']}})
    site[6].extend([review,{"content":"The draft is pending. Nothing has been applied."}])
    return _message(site[2],site[1],'Make the Desk greeting say Hello there.')


def actual_greeting():
    from agents_store import AgentsStore
    with AgentsStore() as agents:return agents.get_by_slug('desk')['greeting']


def test_fresh_harness_proposal_reaches_privacy_notice_and_review_grant(proposal_site):
    from assistant import proposals
    from services import agent_store
    site=proposal_site
    response=draft_and_request(site)
    items=proposals.list()
    assert len(items)==1 and items[0]['state']=='pending'
    assert actual_greeting()=='Welcome'
    assert 'Change text' in response.get('text','') and 'Telegram' in response['text'],response
    grants=agent_store.read('SELECT item FROM chat_review_grants')
    assert [r[0] for r in grants]==[items[0]['id']]
    assert response.get('receipt')


def test_fresh_harness_draft_cannot_be_reported_as_applied(proposal_site):
    from assistant import proposals
    site=proposal_site
    site[6].extend([call('propose_agent_update',{'declared_intent':'action:propose_agent_update','slug':'desk',
        'changes':{'greeting':'Hello there.'},'reasons':{'greeting':'Use the requested wording.'}}),
        {'content':'I applied the greeting change.'}])
    response=_message(site[2],site[1],'Make the Desk greeting say Hello there.')
    assert len(proposals.list())==1 and proposals.list()[0]['state']=='pending'
    assert actual_greeting()=='Welcome'
    assert 'I applied' not in response['text'],response


def browser_reviewed_draft(site):
    """Existing browser review grant is a real prerequisite, not a fake handler."""
    from assistant import proposals
    from services import chat_approval
    item=proposals.create('agent_update','agent:desk',
        [{'path':'greeting','before':'Welcome','after':'Hello there.'}],
        {'greeting':'Use the requested wording.'},'Desk greeting',requested_by=site[1].on_behalf_of,requested_via='telegram')
    assert chat_approval.allow_review_from_browser(site[1].on_behalf_of,site[1].link_id,
        item['id'],item['version'],item['content_hash'])
    return item


def ask_review(site,item):
    site[6].append(call('request_action',{'declared_intent':'action:proposal.apply','name':'proposal.apply',
        'inputs':{'id':item['id']}}))
    from chat.test_apply import acknowledge,wire
    identity=wire(site[1]);payload={**identity,'text':'Show proposal '+item['id'],'want_receipt':True}
    before=len(site[7])
    response=site[2]('/internal/chat/message',payload).json()
    if len(site[7])==before and 'stored' in response.get('text',''):
        acknowledge(site[2],identity,response)
        response=site[2]('/internal/chat/message',payload).json()
    return response


def test_sync_harness_privacy_receipt_acknowledgment_unlocks_actual_review_card(proposal_site):
    from chat.test_apply import acknowledge,wire
    from services import agent_store
    site=proposal_site;item=browser_reviewed_draft(site)
    notice=ask_review(site,item)
    assert notice['kind']=='text' and 'Change text' in notice['text'] and notice.get('receipt'),notice
    assert not agent_store.read('SELECT 1 FROM chat_decision_cards')
    acknowledge(site[2],wire(site[1]),notice)
    assert agent_store.read('SELECT count(*) FROM chat_privacy_notices')[0][0]==1
    card=ask_review(site,item)
    assert card['kind']=='card' and card['card']['kind']=='proposal_review',card
    assert actual_greeting()=='Welcome'


def test_poll_harness_privacy_acknowledgment_unlocks_actual_review_card(proposal_site,monkeypatch):
    from admin_ui.backend.tests.agent.test_agent_action_flows import _delivered
    from services import agent_store,agent_routing
    site=proposal_site;item=browser_reviewed_draft(site)
    monkeypatch.setattr(agent_routing,'SYNC_WINDOW',0.01)
    site[3].hold_harness=True
    initial=ask_review(site,item)
    assert initial['text']==agent_routing.STILL_WORKING
    asyncio.run(site[3].deliver_harness(site[3].turns[-1]))
    delivered=_delivered(site[2])
    assert any('Change text' in text and 'Telegram' in text for text in delivered),delivered
    assert agent_store.read('SELECT count(*) FROM chat_privacy_notices')[0][0]==1
    site[3].hold_harness=False
    card=ask_review(site,item)
    assert card['kind']=='card',card
    assert actual_greeting()=='Welcome'


def acknowledge_existing_privacy(site,item):
    """Use Core's real receipt service to isolate later lifecycle bugs."""
    from services import chat_approval,bot_control
    from chat.test_apply import acknowledge,wire
    notice,proof=chat_approval._offered(site[1],item,site[1].external_id)
    assert proof is None and 'Change text' in notice['text']
    token=bot_control.issue_receipt(site[1],site[1].external_id,privacy_notice=True)
    assert token
    acknowledge(site[2],wire(site[1]),{**notice,'receipt':token})


def browser_approve(site,item):
    from fastapi import FastAPI,Depends
    from fastapi.testclient import TestClient
    from api import proposals as routes
    from services.route_policy import enforce,get_principal
    app=FastAPI(dependencies=[Depends(enforce)])
    app.include_router(routes.router,prefix='/api')
    app.dependency_overrides[get_principal]=lambda:site[1].on_behalf_of
    with TestClient(app) as client:
        return client.post('/api/assistant/proposals/'+item['id']+'/approve',
            json={'version':item['version'],'content_hash':item['content_hash']})


def test_browser_approval_creates_one_authoritative_resume_for_harness_card(proposal_site,monkeypatch):
    from services import agent_store,agent_routing
    from assistant import proposals
    site=proposal_site;item=browser_reviewed_draft(site)
    acknowledge_existing_privacy(site,item)
    card=ask_review(site,item)
    assert card['kind']=='card',card
    _shown(site[2],site[1],card)
    restart_harness_from_persisted_store(site,monkeypatch)
    first=browser_approve(site,item)
    assert first.status_code==200,first.text
    assert first.json()['state']=='approved' and actual_greeting()=='Hello there.'
    again=browser_approve(site,item)
    assert again.status_code==200 and again.json()['applied_revs']==first.json()['applied_revs']
    assert proposals.get(item['id'])['applied_revs']==first.json()['applied_revs']
    site[6].extend([call('get_agent',{'slug':'desk'}),{'content':'The saved greeting is Hello there.'}])
    asyncio.run(agent_routing._resumes())
    resumes=agent_store.read('SELECT resume_id,kind,ref_id,outcome,outcome_seq FROM agent_resumes')
    assert [tuple(row)[1:4] for row in resumes]==[('proposal',item['id'],'executed')]
    first_outcomes=[tuple(row) for row in resumes]
    assert len(site[3].resumes)==1 and site[3].resumes[0]['outcome']=='executed'
    from admin_ui.backend.tests.agent.test_agent_action_flows import _delivered
    delivered=_delivered(site[2])
    assert any('Hello there.' in text for text in delivered),delivered
    asyncio.run(agent_routing._resumes())
    assert len(site[3].resumes)==1
    assert [tuple(row) for row in agent_store.read('SELECT resume_id,kind,ref_id,outcome,outcome_seq FROM agent_resumes')]==first_outcomes


def test_cancelled_proposal_card_cannot_be_applied_by_late_browser_approval(proposal_site):
    from services import agent_store
    site=proposal_site;item=browser_reviewed_draft(site)
    acknowledge_existing_privacy(site,item)
    card=ask_review(site,item)
    assert card['kind']=='card',card
    _shown(site[2],site[1],card)
    def cancel(wire):
        ref=agent_store.read('SELECT ref_id FROM agent_action_refs WHERE kind=\'proposal\'')[0][0]
        return call('cancel_pending',{'declared_intent':'read','card':ref})
    site[6].append(cancel)
    answer=_message(site[2],site[1],'Cancel that greeting change.')
    assert 'cancelled' in answer['text'].lower(),answer
    result=browser_approve(site,item)
    assert result.status_code==409 and 'cancelled' in result.text
    assert actual_greeting()=='Welcome'


def restart_harness_from_persisted_store(site,monkeypatch):
    from ava_bot.harness.agent import Agent
    from ava_bot.harness.core_client import CoreClient,StaleTurn
    from ava_bot.harness.server import TurnBody,ResumeBody
    from services import agent_client
    class Bridge(CoreClient):
        async def _post(self,name,body,**kwargs):
            result=await asyncio.to_thread(site[3].gateway,name,body)
            if result.get('error')=='stale_turn':raise StaleTurn()
            return result
    agent=Agent(None,site[8],Bridge(None,origin='http://127.0.0.1'))
    asyncio.run(agent.reconcile())
    async def post(path,payload):
        if path=='/turn':
            site[3].turns.append(payload)
            accepted=await agent.accept_turn(TurnBody.model_validate(payload))
        elif path=='/resume':
            site[3].resumes.append(payload)
            accepted=await agent.accept_resume(ResumeBody.model_validate(payload))
        elif path=='/cancel':
            await agent.cancel(payload['turn_id'],payload.get('reason','cancelled'))
            return 200,{}
        else:return await site[3].post(path,payload)
        while agent.tasks:await asyncio.gather(*list(agent.tasks.values()))
        return 202,{'accepted':accepted}
    monkeypatch.setattr(agent_client,'post',post)
    monkeypatch.setattr(agent_client,'resume',lambda payload:post('/resume',payload))
    return agent


def test_restart_with_pending_proposal_preserves_cancel_and_blocks_late_approval(proposal_site,monkeypatch):
    from services import agent_store
    site=proposal_site;item=browser_reviewed_draft(site)
    acknowledge_existing_privacy(site,item)
    card=ask_review(site,item)
    assert card['kind']=='card'
    _shown(site[2],site[1],card)
    restart_harness_from_persisted_store(site,monkeypatch)
    ref=agent_store.read('SELECT ref_id FROM agent_action_refs WHERE kind=\'proposal\'')[0][0]
    site[6].append(call('cancel_pending',{'declared_intent':'read','card':ref}))
    answer=_message(site[2],site[1],'Cancel that pending change.')
    assert 'cancelled' in answer['text'].lower(),answer
    assert browser_approve(site,item).status_code==409
    assert actual_greeting()=='Welcome'
    assert not agent_store.read('SELECT 1 FROM agent_resumes WHERE outcome=\'executed\'')
    assert len(site[7])<=12  # Two turns, each under the existing six-round ceiling.


def test_fresh_harness_draft_has_its_own_bound_review_grant(proposal_site):
    from assistant import proposals
    from services import agent_store
    site=proposal_site
    draft_and_request(site)
    item=proposals.list()[0]
    rows=agent_store.read('SELECT item,version,digest,link_id FROM chat_review_grants')
    assert [tuple(r) for r in rows]==[(item['id'],item['version'],item['content_hash'],site[1].link_id)]
    assert actual_greeting()=='Welcome'
