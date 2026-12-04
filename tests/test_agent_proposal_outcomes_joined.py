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


def message(site,text):
    from chat.test_apply import acknowledge,wire
    identity=wire(site[1]);payload={**identity,'text':text,'want_receipt':True}
    before=len(site[7])
    response=site[2]('/internal/chat/message',payload).json()
    if len(site[7])==before and 'stored' in response.get('text',''):
        acknowledge(site[2],identity,response)
        response=site[2]('/internal/chat/message',payload).json()
    return response


def intent_step(site,intent):
    """Lifecycle fixture only: explicitly script the isolated pre-evidence decision."""
    def classify(wire):
        from services.agent_request_safety import CLASSIFIER_PROMPT
        assert wire['messages'][0]['content']==CLASSIFIER_PROMPT
        data=json.loads(wire['messages'][1]['content'])
        assert set(data)=={'operator_request','allowed_action_classes','offer'} and data['offer'] is None
        assert intent.removeprefix('action:') in data['allowed_action_classes'] if intent.startswith('action:') else intent=='read'
        assert wire['tools']==[] and wire['max_tokens']==128
        return {'content':json.dumps({'intent':intent})}
    site[3].classifier_responses.append(classify)
    if site[3].turns:
        from services import agent_store
        previous=agent_store.read("SELECT t.state,i.state FROM agent_turns t JOIN agent_investigations i ON i.id=t.investigation WHERE t.turn_id=?",(site[3].turns[-1]['turn_id'],))
        if previous and tuple(previous[0])==('finished','active'):
            site[6].append({'content':'same'})


def draft_and_request(site):
    from assistant import proposals
    intent_step(site,'action:propose_agent_update')
    site[6].append(call('propose_agent_update',{'declared_intent':'action:propose_agent_update','slug':'desk',
        'changes':{'greeting':'Hello there.'},'reasons':{'greeting':'Use the operator requested greeting.'}}))
    def review(wire):
        result=json.loads(wire['messages'][-1]['content'])
        assert 'proposal_id' in result,result
        item=proposals.get(result['proposal_id'])
        assert item['state']=='pending'
        return call('request_action',{'name':'proposal.apply','inputs':{'id':item['id']}})
    site[6].extend([review,{"content":"The draft is pending. Nothing has been applied."}])
    return message(site,'Make the Desk greeting say Hello there.')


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
    intent_step(site,'action:propose_agent_update')
    site[6].extend([call('propose_agent_update',{'declared_intent':'action:propose_agent_update','slug':'desk',
        'changes':{'greeting':'Hello there.'},'reasons':{'greeting':'Use the requested wording.'}}),
        {'content':'I applied the greeting change.'}])
    response=message(site,'Make the Desk greeting say Hello there.')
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
    intent_step(site,'action:proposal.apply')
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
    # Core pre-freezes an awaiting owner's cancellation follow-up as read.
    site[6].append(cancel)
    answer=message(site,'Cancel that greeting change.')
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
    async def recover():
        await agent.reconcile()
        while agent.tasks:await asyncio.gather(*list(agent.tasks.values()))
    asyncio.run(recover())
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
    # Core pre-freezes this awaiting-owner follow-up; no classifier inference.
    site[6].append(call('cancel_pending',{'declared_intent':'read','card':ref}))
    answer=message(site,'Cancel that pending change.')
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


def action_card(site):
    intent_step(site,'action:service.restart')
    site[6].append(call('request_action',{'name':'service.restart','inputs':{'service':'admin_ui'}}))
    card=message(site,'Restart the admin service.')
    assert card['kind']=='card'
    _shown(site[2],site[1],card)
    from services import agent_store
    return agent_store.read("SELECT ref_id FROM agent_action_refs WHERE kind='action'")[0][0]


def test_unknown_dispatch_keeps_uncertainty_and_stable_sequence_after_cleanup(proposal_site):
    from services import agent_store,agent_routing
    site=proposal_site;ref=action_card(site)
    with agent_store.store().transaction() as db:
        db.execute("UPDATE chat_action_intents SET state='deferred' WHERE id=?",(ref,))
        db.execute("DELETE FROM agent_resumes WHERE ref_id=?",(ref,))  # Retention may remove an earlier phase.
        db.execute("UPDATE chat_action_intents SET state='unknown',result='Dispatch outcome is unknown.' WHERE id=?",(ref,))
    row=agent_store.read('SELECT outcome,outcome_seq FROM agent_resumes WHERE ref_id=?',(ref,))[0]
    assert tuple(row)==('unknown',2)
    asyncio.run(agent_routing._resumes())
    from admin_ui.backend.tests.agent.test_agent_action_flows import _delivered
    texts=_delivered(site[2])
    assert any('could not determine' in text for text in texts),texts
    assert all('nothing changed' not in text.lower() for text in texts)
    assert not site[4]


def ungranted_draft(site,owner=None):
    from assistant import proposals
    return proposals.create('agent_update','agent:desk',[{'path':'greeting','before':'Welcome','after':'Hello there.'}],
        {'greeting':'Use requested wording.'},'Desk greeting',requested_by=owner or site[1].on_behalf_of,requested_via='telegram')


@pytest.mark.parametrize('fault',['other_owner','superseded','deleted','stale_version','wrong_hash','reader'])
def test_prepared_review_grant_rechecks_exact_owner_and_live_revision(proposal_site,people,fault):
    from assistant import proposals
    from assistant.runtime import ProposalRef
    from services import chat_approval,agent_store
    from services.revisions import RevisionStore
    site=proposal_site;owner=people[1][1].on_behalf_of if fault=='other_owner' else None
    item=ungranted_draft(site,owner)
    if fault in {'superseded','deleted'}:
        with RevisionStore()._connect() as db:
            if fault=='deleted':db.execute('DELETE FROM proposals WHERE id=?',(item['id'],))
            else:db.execute("UPDATE proposals SET state='superseded' WHERE id=?",(item['id'],))
    ref=ProposalRef(id=item['id'],version=item['version']+(fault=='stale_version'),
        content_hash='f'*64 if fault=='wrong_hash' else item['content_hash'],summary=item['summary'])
    actor=people[1][2] if fault=='reader' else site[1]
    assert chat_approval.grant_prepared_review(actor,actor.external_id,[ref]) is None
    assert not agent_store.read('SELECT 1 FROM chat_review_grants')


def test_success_shaped_old_tool_reference_cannot_mint_another_turns_grant(proposal_site,monkeypatch):
    from assistant import dispatcher
    from services import agent_store
    site=proposal_site;item=ungranted_draft(site)
    async def old_reference(*args,**kwargs):
        return {'result':{'proposal_id':item['id'],'version':item['version'],'content_hash':item['content_hash'],'summary':item['summary']}}
    monkeypatch.setattr(dispatcher,'call_tool_envelope',old_reference)
    intent_step(site,'action:propose_agent_update')
    site[6].extend([call('propose_agent_update',{'slug':'desk','changes':{'greeting':'Hello there.'},'reasons':{'greeting':'Requested.'}}),{'content':'The draft is pending.'}])
    message(site,'Prepare a new greeting.')
    assert not agent_store.read('SELECT 1 FROM chat_review_grants')


def test_sync_privacy_preflight_and_foreign_receipt_do_not_acknowledge_delivery(proposal_site,people):
    from chat.test_apply import wire
    from services import agent_store
    site=proposal_site;item=browser_reviewed_draft(site)
    notice=ask_review(site,item)
    base={**wire(site[1]),'receipt':notice['receipt']}
    assert site[2]('/internal/chat/message',{**base,'kind':'check_delivery'}).status_code==200
    assert not agent_store.read('SELECT 1 FROM chat_privacy_notices')
    foreign={**wire(people[1][1]),'receipt':notice['receipt'],'native':'privacy-foreign'}
    site[2]('/internal/chat/message',{**foreign,'kind':'delivered'})
    assert not agent_store.read('SELECT 1 FROM chat_privacy_notices')


@pytest.mark.parametrize('outcome',['uncertain','expired_lease'])
def test_poll_privacy_requires_current_successful_native_ack(proposal_site,monkeypatch,outcome):
    from services import agent_store,agent_routing
    from chat.installations import source
    site=proposal_site;item=browser_reviewed_draft(site)
    monkeypatch.setattr(agent_routing,'_now',lambda:site[5][0])
    monkeypatch.setattr(agent_routing,'SYNC_WINDOW',0.01)
    site[3].hold_harness=True
    ask_review(site,item)
    asyncio.run(site[3].deliver_harness(site[3].turns[-1]))
    exchange=lambda **cmd:site[2]('/internal/chat/deliveries',{'channel':'telegram',**source(),**cmd})
    listed=exchange(op='list').json()['items']
    assert listed
    claim=exchange(op='claim',handle=listed[-1]['handle']).json()
    exchange(op='attempt',receipt=claim['receipt'])
    assert not agent_store.read('SELECT 1 FROM chat_privacy_notices')
    if outcome=='expired_lease':
        site[5][0]+=61
        exchange(op='finish',receipt=claim['receipt'],outcome='sent')
    else:exchange(op='finish',receipt=claim['receipt'],outcome='uncertain')
    assert not agent_store.read('SELECT 1 FROM chat_privacy_notices')


def test_browser_success_reconciles_before_timeout_without_replaying_apply(proposal_site,monkeypatch):
    from services import agent_store,agent_routing
    from chat.test_apply import wire
    site=proposal_site;item=browser_reviewed_draft(site)
    monkeypatch.setattr(agent_routing,'_now',lambda:site[5][0])
    acknowledge_existing_privacy(site,item)
    card=ask_review(site,item);_shown(site[2],site[1],card)
    restart_harness_from_persisted_store(site,monkeypatch)
    assert browser_approve(site,item).status_code==200
    site[6].extend([call('get_agent',{'slug':'desk'}),{'content':'The greeting is saved.'}])
    site[5][0]+=agent_routing.TURN_SECONDS+601
    asyncio.run(agent_routing._timeouts())
    assert actual_greeting()=='Hello there.'
    assert [r[0] for r in agent_store.read('SELECT outcome FROM agent_resumes')]==['executed']
    assert not agent_store.read('SELECT 1 FROM agent_replies WHERE text=?',(agent_routing.TIMED_OUT,))


@pytest.mark.parametrize('state',['pending','deleted','superseded'])
def test_unresolved_or_deleted_proposal_never_becomes_executed(proposal_site,monkeypatch,state):
    from services import agent_store,agent_routing
    from services.revisions import RevisionStore
    site=proposal_site;item=browser_reviewed_draft(site)
    acknowledge_existing_privacy(site,item)
    card=ask_review(site,item);_shown(site[2],site[1],card)
    with RevisionStore()._connect() as db:
        if state=='deleted':db.execute('DELETE FROM proposals WHERE id=?',(item['id'],))
        elif state=='superseded':db.execute("UPDATE proposals SET state='superseded' WHERE id=?",(item['id'],))
    asyncio.run(agent_routing._resumes())
    assert not agent_store.read("SELECT 1 FROM agent_resumes WHERE outcome='executed'")
    assert actual_greeting()=='Welcome'
    if state=='pending':assert not agent_store.read('SELECT 1 FROM agent_resumes')


def test_revoked_actor_cannot_receive_or_resume_browser_approved_result(proposal_site,monkeypatch):
    from services import agent_store,agent_routing
    site=proposal_site;item=browser_reviewed_draft(site)
    acknowledge_existing_privacy(site,item)
    card=ask_review(site,item);_shown(site[2],site[1],card)
    assert browser_approve(site,item).status_code==200
    with site[0].transaction() as db:
        db.execute("UPDATE accounts SET role='viewer' WHERE id=?",(site[1].on_behalf_of.id,))
    asyncio.run(agent_routing._resumes())
    assert not site[3].resumes
    assert not agent_store.read('SELECT 1 FROM agent_resumes WHERE delivered_at>0')
    assert actual_greeting()=='Hello there.'


def test_cancel_after_persisted_browser_decision_never_promises_undo(proposal_site):
    from services import agent_store
    from services.revisions import RevisionStore
    from assistant import proposals
    site=proposal_site;item=browser_reviewed_draft(site)
    acknowledge_existing_privacy(site,item)
    card=ask_review(site,item);_shown(site[2],site[1],card)
    with RevisionStore()._connect() as db:
        db.execute('INSERT INTO proposal_decisions VALUES(?,?,?)',(item['id'],site[1].on_behalf_of.id,'2026-12-04T00:00:00+00:00'))
    site[6].append(call('cancel_pending',{'card':item['id']}))
    answer=message(site,'Cancel the pending greeting change.')
    assert 'nothing was changed' not in answer['text'].lower(),answer
    assert 'cannot cancel' in answer['text'].lower(),answer
    assert not agent_store.read('SELECT 1 FROM agent_card_cancellations WHERE ref_id=?',(item['id'],))
    assert proposals.get(item['id'])['state']=='pending'


def test_concurrent_duplicate_resume_is_journaled_and_reported_once(proposal_site,monkeypatch):
    from services import agent_routing,agent_store,agent_client
    site=proposal_site;item=browser_reviewed_draft(site)
    acknowledge_existing_privacy(site,item)
    card=ask_review(site,item);_shown(site[2],site[1],card)
    agent=restart_harness_from_persisted_store(site,monkeypatch)
    assert browser_approve(site,item).status_code==200
    original_resume=agent_client.resume
    original_seen=agent.store.resume_seen
    async def duplicate(payload):
        arrivals=0;both=asyncio.Event()
        async def seen(*args):
            nonlocal arrivals
            result=await original_seen(*args)
            arrivals+=1
            if arrivals==2:both.set()
            await both.wait()
            return result
        monkeypatch.setattr(agent.store,'resume_seen',seen)
        results=await asyncio.gather(original_resume(payload),original_resume(payload))
        return results[0]
    monkeypatch.setattr(agent_client,'resume',duplicate)
    site[6].extend([call('get_agent',{'slug':'desk'}),{'content':'The saved greeting is Hello there.'}])
    asyncio.run(agent_routing._resumes())
    events=site[8].events(site[3].turns[0]['investigation'])
    assert len([e for e in events if e['kind']=='resume'])==1
    from admin_ui.backend.tests.agent.test_agent_action_flows import _delivered
    assert len([text for text in _delivered(site[2]) if 'Hello there.' in text])==1


def test_recorded_resume_survives_crash_before_spawn_and_restarts_once(proposal_site,monkeypatch):
    from services import agent_routing,agent_store
    site=proposal_site;item=browser_reviewed_draft(site)
    acknowledge_existing_privacy(site,item)
    card=ask_review(site,item);_shown(site[2],site[1],card)
    agent=restart_harness_from_persisted_store(site,monkeypatch)
    assert browser_approve(site,item).status_code==200
    def crash(*args):raise RuntimeError('synthetic crash after durable receipt')
    monkeypatch.setattr(agent,'_spawn',crash)
    with pytest.raises(RuntimeError,match='synthetic crash'):
        asyncio.run(agent_routing._resumes())
    old=site[3].turns[0]
    pending=site[8].turn(old['turn_id'])
    assert pending['meta']['resume']['ref_id']==item['id'] and pending['state']=='running'
    site[6].extend([call('get_agent',{'slug':'desk'}),{'content':'The saved greeting is Hello there.'}])
    restart_harness_from_persisted_store(site,monkeypatch)
    assert site[8].turn(old['turn_id'])['meta'].get('resume') is None
    asyncio.run(agent_routing._resumes())
    events=site[8].events(old['investigation'])
    assert len([e for e in events if e['kind']=='resume'])==1
    from admin_ui.backend.tests.agent.test_agent_action_flows import _delivered
    assert len([text for text in _delivered(site[2]) if 'Hello there.' in text])==1
    assert actual_greeting()=='Hello there.'


def test_timeout_after_accepted_execution_never_claims_nothing_changed(proposal_site,monkeypatch):
    from services import agent_store,agent_routing,agent_client
    site=proposal_site;item=browser_reviewed_draft(site)
    monkeypatch.setattr(agent_routing,'_now',lambda:site[5][0])
    acknowledge_existing_privacy(site,item)
    card=ask_review(site,item);_shown(site[2],site[1],card)
    assert browser_approve(site,item).status_code==200
    async def unavailable_worker(payload):return 202,{'accepted':'accepted'}
    monkeypatch.setattr(agent_client,'resume',unavailable_worker)
    asyncio.run(agent_routing._resumes())
    site[5][0]+=agent_routing.TURN_SECONDS+601
    with site[0].transaction() as db:
        db.execute("UPDATE agent_turns SET admitted_at=0 WHERE state='awaiting'")
    asyncio.run(agent_routing._timeouts())
    texts=[r[0] for r in agent_store.read("SELECT text FROM agent_replies WHERE kind='notice'")]
    assert any('checking' in t.lower() or 'could not determine' in t.lower() for t in texts),texts
    assert all('nothing changed' not in t.lower() for t in texts),texts
    assert actual_greeting()=='Hello there.'


@pytest.mark.parametrize('bound_identity',[False,True])
def test_deferred_reply_cannot_consume_newer_terminal_resume(tmp_path,bound_identity):
    from ava_bot.harness.store import Store
    path=tmp_path/'resume-race.db';store=Store(path)
    store.accept_turn('t','inv',{'conversation_epoch':1},{'text':'Change it.'})
    deferred={'resume_id':'d','turn_id':'t','investigation':'inv','kind':'proposal','ref_id':'p','outcome':'deferred','outcome_seq':1}
    terminal={**deferred,'resume_id':'e','outcome':'executed','outcome_seq':2}
    assert store.accept_resume(deferred)=='accepted'
    assert store.accept_resume(terminal)=='accepted'
    options={'resume_identity':('d','proposal','p',1)} if bound_identity else {}
    result=store.enqueue_reply('t','interim','Queued.',[],state='awaiting',**options)
    assert result is None
    assert store.turn('t')['meta']['resume']==terminal and store.turn('t')['state']=='running'
    assert store.accept_resume(terminal)=='duplicate'
    store.close();store=Store(path)  # Crash after old worker finished, before terminal worker spawns.
    assert store.turn('t')['meta']['resume']==terminal
    key=('e','proposal','p',2)
    assert store.enqueue_reply('t','final','Verified.',[],state='finished',resume_identity=key)
    assert store.enqueue_reply('t','final','Verified.',[],state='finished',resume_identity=key) is None
    assert store.turn('t')['meta']['resume'] is None
    assert len(store.turn('t')['meta']['pending'])==1
    store.close()


def test_superseded_current_revision_cannot_verify_old_change_or_repeat_saved_greeting(proposal_site):
    from services import agent_store,agent_routing,agent_turns
    from services.agent_postconditions import dispatch_record,evaluate,NOT_VERIFIED
    from services import chat_actions
    from api.agent_gateway import _postcondition_result
    from agents_store import AgentsStore
    site=proposal_site;item=browser_reviewed_draft(site)
    acknowledge_existing_privacy(site,item)
    card=ask_review(site,item);_shown(site[2],site[1],card)
    assert browser_approve(site,item).status_code==200
    agent_routing._reconcile_proposals()
    record=dispatch_record(item['id'],'proposal.apply')
    assert record['outcome']=='executed'
    with AgentsStore() as agents:agents.update('desk',greeting='A later greeting.')
    result={'found':True,'revision':{'rev':record['revision'],'state':'committed'}}
    condition=chat_actions.ACTIONS['proposal.apply'].postcondition
    assert evaluate(condition,{'id':item['id']},record,'get_change',result)==NOT_VERIFIED
    turn_payload=site[3].turns[0]
    turn=agent_turns.resolve(turn_payload['turn_id'],turn_payload['investigation'],turn_payload['conversation_epoch'])[0]
    observed=_postcondition_result(turn,'get_change',result)
    assert observed['ok'] is False and 'summary' not in observed
    assert dispatch_record(item['id'],'proposal.apply')['outcome']=='executed'  # Historical write still happened.


@pytest.mark.parametrize('proof',['absent','invented','mismatched'])
def test_legacy_revision_authority_only_applies_when_bound_proof_is_absent(proposal_site,proof):
    from services import agent_store
    from services.agent_postconditions import dispatch_record
    site=proposal_site
    with site[0].transaction() as db:
        db.execute("INSERT INTO chat_approval_results(item,action,version,digest,revision,account,channel,day) VALUES('legacy-ref','apply',1,'legacy-digest',7,?,'telegram',0)",(site[1].on_behalf_of.id,))
        if proof!='absent':
            payload={'id':'legacy-ref','_proposal_proof':{'version':1,'digest':'invented' if proof=='invented' else 'different'}}
            db.execute("INSERT INTO agent_action_refs VALUES('legacy-ref','legacy-turn','proposal','proposal.apply',?,0)",(json.dumps(payload),))
    record=dispatch_record('legacy-ref','proposal.apply')
    if proof=='absent':assert record['revision']==7 and record['state']=='done'
    else:assert record.get('revision') is None and record.get('outcome')!='executed'


def pending_refs_before_approved(site,item):
    """Seed 64 real journal-pending refs ahead of a later, actually approved card."""
    from services import agent_store
    from services.revisions import RevisionStore
    from assistant import proposals
    actual=dict(agent_store.read('SELECT * FROM agent_action_refs WHERE ref_id=?',(item['id'],))[0])
    template=dict(agent_store.read('SELECT * FROM agent_turns WHERE turn_id=?',(actual['turn_id'],))[0])
    with site[0].transaction() as db:db.execute('DELETE FROM agent_action_refs WHERE ref_id=?',(item['id'],))
    for index in range(64):
        pending=ungranted_draft(site)
        ref=f'{index+1:032x}'
        with RevisionStore()._connect() as db:db.execute('UPDATE proposals SET id=? WHERE id=?',(ref,pending['id']))
        turn={**template,'turn_id':f'pending-{index}','request_id':f'pending-{index}','admitted_at':template['admitted_at']}
        with site[0].transaction() as db:
            names=','.join(turn);marks=','.join('?' for _ in turn)
            db.execute(f'INSERT INTO agent_turns({names}) VALUES({marks})',tuple(turn.values()))
            payload={'id':ref,'_proposal_proof':{'version':pending['version'],'digest':pending['content_hash']}}
            db.execute("INSERT INTO agent_action_refs VALUES(?,?,'proposal','proposal.apply',?,0)",(ref,turn['turn_id'],json.dumps(payload)))
    with site[0].transaction() as db:
        db.execute('INSERT INTO agent_action_refs VALUES(?,?,?,?,?,?)',tuple(actual.values()))
    return actual['turn_id']


@pytest.mark.parametrize('check',['timeout','rotation'])
def test_reconciliation_rotates_past_64_pending_and_timeout_reads_real_source(proposal_site,check):
    from services import agent_store,agent_routing
    site=proposal_site;item=browser_reviewed_draft(site)
    acknowledge_existing_privacy(site,item)
    card=ask_review(site,item);_shown(site[2],site[1],card)
    assert browser_approve(site,item).status_code==200
    turn_id=pending_refs_before_approved(site,item)
    if check=='timeout':
        assert 'nothing changed' not in agent_routing._timeout_text(turn_id).lower()
        return
    agent_routing._reconcile_proposals()
    agent_routing._reconcile_proposals()
    assert agent_store.read("SELECT outcome FROM agent_resumes WHERE ref_id=?",(item['id'],))[0][0]=='executed'


def legacy_card(site):
    from services import agent_store
    item=browser_reviewed_draft(site)
    acknowledge_existing_privacy(site,item)
    card=ask_review(site,item);_shown(site[2],site[1],card)
    with site[0].transaction() as db:
        row=db.execute('SELECT inputs_json FROM agent_action_refs WHERE ref_id=?',(item['id'],)).fetchone()
        inputs=json.loads(row[0]);inputs.pop('_proposal_proof')
        db.execute('UPDATE agent_action_refs SET inputs_json=? WHERE ref_id=?',(json.dumps(inputs),item['id']))
    return item


def legacy_apply(site,item):
    from chat.test_apply import wire
    result=site[2]('/internal/chat/proposal-decision',{**wire(site[1]),'action':'apply','native':'901'})
    assert result.status_code==200,result.text
    assert actual_greeting()=='Hello there.'
    from services import agent_store
    assert agent_store.read('SELECT 1 FROM chat_approval_results WHERE item=?',(item['id'],))


@pytest.mark.parametrize('source',['pending','executed','unrecorded','deleted','invalid'])
def test_legacy_proposal_lifecycle_keeps_absence_distinct_from_invalid_proof(proposal_site,source):
    from services import agent_store,agent_routing
    from services.revisions import RevisionStore
    site=proposal_site;item=legacy_card(site)
    if source in {'executed','invalid'}:legacy_apply(site,item)
    elif source=='unrecorded':assert browser_approve(site,item).status_code==200
    elif source=='deleted':
        with RevisionStore()._connect() as db:db.execute('DELETE FROM proposals WHERE id=?',(item['id'],))
    if source=='invalid':
        with site[0].transaction() as db:
            inputs={'id':item['id'],'_proposal_proof':{'version':item['version'],'digest':'f'*64}}
            db.execute('UPDATE agent_action_refs SET inputs_json=? WHERE ref_id=?',(json.dumps(inputs),item['id']))
    if source=='executed':
        turn_id=agent_store.read('SELECT turn_id FROM agent_action_refs WHERE ref_id=?',(item['id'],))[0][0]
        assert 'nothing changed' not in agent_routing._timeout_text(turn_id).lower()
    agent_routing._reconcile_proposals()
    outcomes=[r[0] for r in agent_store.read('SELECT outcome FROM agent_resumes WHERE ref_id=?',(item['id'],))]
    assert outcomes==([] if source=='pending' else ['executed'] if source=='executed' else ['unknown'])


@pytest.mark.parametrize('state',['finished','revoked'])
def test_legacy_closed_or_revoked_turn_never_reconciles_an_outcome(proposal_site,state):
    from services import agent_store,agent_routing,agent_turns
    site=proposal_site;item=legacy_card(site)
    legacy_apply(site,item)
    turn_id=agent_store.read('SELECT turn_id FROM agent_action_refs WHERE ref_id=?',(item['id'],))[0][0]
    agent_turns.set_state(turn_id,state)
    agent_routing._reconcile_proposals()
    assert not agent_store.read('SELECT 1 FROM agent_resumes WHERE ref_id=?',(item['id'],))
