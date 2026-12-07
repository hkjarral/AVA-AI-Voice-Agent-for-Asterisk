"""Agent request contract regressions: late cards, recoverable reads and final budgets."""
import pytest
from chat.test_apply import draft  # noqa:F401
from .test_agent_gateway import agent,env  # noqa:F401
from .test_agent_action_flows import flow,people,signed,ready,_message,_shown,_confirm,_turn,_settle  # noqa:F401
from services import agent_store,agent_turns

@pytest.mark.parametrize('code',['unknown_tool','not_found','forbidden'])
def test_read_errors_remain_recoverable(agent,monkeypatch,code):
    from assistant import dispatcher
    async def refused(*a,**kw):raise dispatcher.ToolError(code)
    monkeypatch.setattr(dispatcher,'call_tool_envelope',refused)
    post,turn,_,_=agent
    result=post('tool',env(turn,name='get_call',arguments={'call_id':'synthetic'},declared_intent='read')).json()
    assert result=={'error':code}
    assert agent_store.read('SELECT state FROM agent_turns WHERE turn_id=?',(turn.turn_id,))[0][0]=='admitted'


def test_proposal_errors_have_fixed_terminal_words(agent,monkeypatch):
    from assistant import dispatcher
    from services.agent_response_words import refusal_sentence
    async def refused(*a,**kw):raise dispatcher.ToolError('not_found')
    monkeypatch.setattr(dispatcher,'call_tool_envelope',refused)
    post,turn,_,_=agent
    result=post('tool',env(turn,name='propose_agent_update',arguments={},declared_intent='action:propose_agent_update')).json()
    assert result=={'error':'not_found','answer_text':refusal_sentence('not_found'),'terminal':True}


@pytest.mark.parametrize('ceiling',['rounds','tool_calls','prompt_tokens','model_wall_s'])
def test_investigation_ceiling_refuses_action_despite_turn_allowance(agent,monkeypatch,ceiling):
    from services import agent_routing
    post,turn,_,_=agent
    budget=dict(agent_turns.DEFAULT_BUDGET);budget[ceiling]=0
    monkeypatch.setattr(agent_routing,'agent_config',lambda:{'budget':budget})
    assert post('action',env(turn,name='service.restart',inputs={'service':'ai_engine'},declared_intent='action:service.restart')).json()=={'error':'not_requested'}
    assert agent_store.read('SELECT count(*) FROM chat_action_intents')[0][0]==0


def test_declared_action_still_allowed_with_investigation_room(agent,monkeypatch):
    from services import agent_routing,agent_request_safety
    post,turn,_,_=agent
    monkeypatch.setattr(agent_routing,'agent_config',lambda:{'budget':dict(agent_turns.DEFAULT_BUDGET)})
    agent_request_safety.freeze(turn,'action:service.restart')
    assert agent_request_safety.requested(turn,'service.restart')


@pytest.mark.parametrize('code',['disabled','approver_required'])
def test_new_action_refusal_words_are_fixed(code):
    from services.agent_response_words import refusal_sentence
    sentence=refusal_sentence(code)
    assert sentence and 'administrator approval card' not in sentence


@pytest.mark.asyncio
async def test_self_description_available_to_authenticated_sender_without_call_grant():
    from services.principal import Principal
    from assistant.dispatcher import call_tool
    person=Principal('user','synthetic-self','Self',frozenset(),False)
    assert (await call_tool(person,'self_description',{}))['text']=='I have no granted operations in this chat.'


@pytest.mark.asyncio
async def test_unknown_resource_gives_bounded_permitted_candidates():
    from services.principal import Principal
    from assistant.dispatcher import call_tool,ToolError
    person=Principal('user','synthetic-reader','Reader',frozenset({'calls.read','config.read'}),False)
    with pytest.raises(ToolError) as refusal:
        await call_tool(person,'ava_read',{'resource':'calls.made_up'})
    guide=refusal.value.valid_arguments
    assert guide and guide['resource_candidates']
    assert 'calls.recent_summaries' in guide['resource_candidates']
    import json
    assert len(json.dumps(guide).encode())<=4096


def test_chat_approval_rechecks_tombstone_inside_writer_lock(draft,signed,monkeypatch):
    from chat.test_apply import review_and_deliver
    from services import agent_cancellation,chat_approval
    from assistant import proposals
    store,person,proof=draft
    review_and_deliver(signed,person,proof,'in-lock-native')
    # Model the committed account tombstone/journal-rejection crash gap. A
    # preflight before the lock may have observed no cancellation.
    with store.transaction() as db:
        db.execute('INSERT INTO agent_card_cancellations(ref_id,scope,link_id,kind,version,digest,at,settled) VALUES(?,?,?,?,?,?,?,0)',
                   (proof['id'],chat_approval._scope(person,person.external_id),person.link_id,'proposal',proof['version'],proof['hash'],1))
    result=chat_approval.decide(person,person.external_id,action='apply',native='in-lock-native',proof=proof)
    assert result=={'cancelled':True,'text':agent_cancellation.CANCELLED}
    assert proposals.get(proof['id'])['state']=='pending'
    from services.revisions import RevisionStore
    with RevisionStore()._connect() as db:
        exists=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_decision_outbox'").fetchone()
        assert not exists or db.execute('SELECT count(*) FROM chat_decision_outbox').fetchone()[0]==0


@pytest.mark.parametrize('failure',['refused','unavailable'])
def test_late_card_handoff_failure_shows_card_and_one_durable_notice(flow,monkeypatch,failure):
    from services import agent_client,agent_routing
    from .test_agent_action_flows import _delivered
    store,person,_,signed,model,restarts,_,clock=flow
    monkeypatch.setattr(agent_routing,'SYNC_WINDOW',.01)
    _message(signed,person,'Restart Admin')
    old=_turn(model)
    assert model.call('action',old,name='service.restart',inputs={'service':'admin_ui'})['card']['state']=='prepared'
    assert _delivered(signed)==[agent_routing.CARD_LATE]
    attempts=[]
    async def failed(path,payload):
        attempts.append(payload['turn_id'])
        if failure=='unavailable':raise agent_client.AgentUnavailable()
        return 503,{'error':'unavailable'}
    monkeypatch.setattr(agent_client,'post',failed)
    response=_message(signed,person,'Please explain the pending request')
    assert response['kind']=='card'
    assert len(attempts)==(2 if failure=='unavailable' else 1)
    assert len(set(attempts))==1
    failed_turn=attempts[0]
    assert agent_store.read('SELECT state FROM agent_turns WHERE turn_id=?',(failed_turn,))[0][0]=='failed'
    assert _delivered(signed)==[agent_routing.HANDOFF_FAILED]
    assert _delivered(signed)==[]
    assert not restarts


def test_authorized_proposal_privacy_guidance_does_not_claim_approver_missing(flow,draft):
    store,person,_,signed,model,restarts,_,clock=flow
    _,_,proof=draft
    seen=[]
    def requested(turn):
        result=model.call('action',turn,name='proposal.apply',inputs={'id':proof['id']},declared_intent='action:proposal.apply')
        seen.append(result)
        model.call('reply',turn,reply_seq=1,kind='final',text=result['answer_text'])
    model.on_turn=requested
    from chat.test_apply import wire,acknowledge
    command={**wire(person),'text':'Prepare the greeting proposal for review','want_receipt':True}
    response=signed('/internal/chat/message',command).json()
    if not seen:
        acknowledge(signed,wire(person),response)
        response=signed('/internal/chat/message',command).json()
    assert seen[0]['terminal'] is True
    assert 'stored by' in seen[0]['answer_text']
    assert 'cannot approve' not in response['text']


def test_proposal_admission_refusal_has_fixed_terminal_words(agent,monkeypatch):
    from assistant import dispatcher
    from services.agent_response_words import refusal_sentence
    async def refused(*a,**kw):raise dispatcher.Denied('forbidden')
    monkeypatch.setattr(dispatcher,'call_tool_envelope',refused)
    post,turn,_,_=agent
    result=post('tool',env(turn,name='propose_agent_update',arguments={},declared_intent='action:propose_agent_update')).json()
    assert result=={'error':'denied(forbidden)','answer_text':refusal_sentence('forbidden'),'terminal':True}
