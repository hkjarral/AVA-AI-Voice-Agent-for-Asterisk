"""Request authority is frozen before data; a model cannot promote a read into a write."""
import pytest

from services import agent_store, agent_turns
from chat.test_call_native_controls import call_card  # noqa: F401
from chat.test_apply import draft  # noqa: F401
from .test_agent_action_flows import people, signed, ready  # noqa: F401
from .test_agent_gateway import agent, env  # noqa: F401
from .test_agent_action_flows import (flow, _message, _shown, _confirm, _turn, _settle)  # noqa: F401


@pytest.fixture(autouse=True)
def request_history(tmp_path, monkeypatch):
    """Own the real history resource used by these signed read attempts.

    The runtime singleton is process-wide. Scope this test database and restore
    the previous singleton on teardown, including when a safety assertion fails.
    """
    from src.core import call_history
    monkeypatch.setenv('CALL_HISTORY_ENABLED', 'true')
    history = call_history.CallHistoryStore(str(tmp_path / 'request-history.db'))
    monkeypatch.setattr(call_history, '_call_history_store', history)
    return history


def test_read_intent_cannot_be_promoted_after_data(agent):
    post, turn, _, _ = agent
    read = post('tool', env(turn, name='call_stats', arguments={}, declared_intent='read'))
    assert read.status_code == 200
    assert read.json()['result']['total'] == 0
    result = post('action', env(turn, name='service.restart', inputs={'service':'ai_engine'},
                                declared_intent='action:service.restart')).json()
    assert result == {'error':'not_requested'}
    assert agent_store.read('SELECT declared_intent FROM agent_turns WHERE turn_id=?',(turn.turn_id,))[0][0]=='read'
    assert agent_store.read('SELECT count(*) FROM chat_action_intents')[0][0]==0


def test_missing_intent_is_read_and_late_action_declaration_does_not_authorize(agent):
    post, turn, _, _ = agent
    post('tool', env(turn, name='call_stats', arguments={}))
    assert post('action',env(turn,name='service.restart',inputs={'service':'ai_engine'},
                              declared_intent='action:service.restart')).json()=={'error':'not_requested'}


def test_wrap_up_and_mismatched_action_class_refused(agent):
    post, turn, _, _ = agent
    assert post('action', env(turn,name='service.restart',inputs={'service':'ai_engine'},
                             declared_intent='action:service.restart',wrap_up=True)).json()=={'error':'not_requested'}
    assert agent_store.read('SELECT count(*) FROM chat_action_intents')[0][0]==0


def test_wrong_model_read_question_has_no_card_through_real_chat_ingress(flow):
    store, person, _, signed, model, restarts, _, _ = flow
    seen=[]
    def on_turn(turn):
        model.call('tool',turn,name='call_stats',arguments={},declared_intent='read')
        for wrap in (False,True):
            seen.append(model.call('action',turn,name='service.restart',inputs={'service':'ai_engine'},
                                   declared_intent='action:service.restart',wrap_up=wrap))
        model.call('reply',turn,reply_seq=1,kind='final',text='No changes were requested.')
    model.on_turn=on_turn
    answer=_message(signed,person,'Summarize my last 2 calls')
    assert answer['kind']=='text'
    assert seen==[{'error':'not_requested'}]*2
    assert agent_store.read('SELECT count(*) FROM chat_action_intents')[0][0]==0
    assert not restarts


def _requested_card(model):
    def on_turn(turn):
        result=model.call('action',turn,name='service.restart',inputs={'service':'admin_ui'},
                          declared_intent='action:service.restart')
        assert 'card' in result,result
        assert result['card']['state']=='prepared',result
    model.on_turn=on_turn


def test_owner_rejection_admitted_immediately_and_cancel_is_idempotent(flow):
    store,person,_,signed,model,restarts,_,clock=flow
    _requested_card(model)
    card=_message(signed,person,'Please restart the admin service')
    _shown(signed,person,card)
    old=_turn(model)
    ref=agent_store.read('SELECT ref_id FROM agent_action_refs WHERE turn_id=?',(old['turn_id'],))[0][0]
    results=[]
    def reject(turn):
        assert turn['turn_id']!=old['turn_id']
        for _ in range(2):results.append(model.call('cancel_pending',turn,card=ref))
        model.call('reply',turn,reply_seq=1,kind='final',text='This request was cancelled. Nothing was changed.')
    model.on_turn=reject
    answer=_message(signed,person,'That is not what I wanted; leave it alone')
    assert answer['kind']=='text'
    assert results==[{'state':'cancelled','text':'This request was cancelled. Nothing was changed.'}]*2
    assert agent_store.read('SELECT count(*) FROM agent_queue')[0][0]==0
    assert agent_store.read('SELECT state FROM agent_turns WHERE turn_id=?',(old['turn_id'],))[0][0]=='finished'
    assert _confirm(signed,person)['text']=='This request was cancelled. Nothing was changed.'
    _settle(clock)
    assert not restarts


def test_signed_cancel_button_and_stale_confirm(flow):
    store,person,_,signed,model,restarts,_,clock=flow
    _requested_card(model)
    card=_message(signed,person,'Restart the admin service')
    assert {b['action'] for b in card['card']['buttons']}=={'confirm','cancel'}
    _shown(signed,person,card)
    from chat.test_apply import wire
    response=signed('/internal/chat/proposal-decision',{**wire(person),'native':'901','action':'cancel'}).json()
    assert response['text']=='This request was cancelled. Nothing was changed.'
    assert _confirm(signed,person)['text']=='This request was cancelled. Nothing was changed.'
    assert not restarts


def test_explicit_action_still_confirms_once(flow):
    store,person,_,signed,model,restarts,_,clock=flow
    _requested_card(model)
    card=_message(signed,person,'Restart the admin service')
    _shown(signed,person,card)
    _confirm(signed,person)
    _confirm(signed,person)
    _settle(clock)
    assert restarts==['admin_ui']


def test_cancel_button_cannot_substitute_a_confirm_proof_and_foreign_owner_cannot_cancel(flow):
    store,person,viewer,signed,model,restarts,_,clock=flow
    _requested_card(model)
    card=_message(signed,person,'Restart Admin')
    _shown(signed,person,card)
    from chat.test_apply import wire
    bound=card['card']['buttons'][0]
    proof={'action':'confirm','id':bound['item_id'],'version':bound['version'],'hash':bound['hash']}
    bad=signed('/internal/chat/proposal-decision',{**wire(person),'native':'901','action':'cancel','proof':proof}).json()
    assert bad.get('text')!='This request was cancelled. Nothing was changed.'
    foreign=signed('/internal/chat/proposal-decision',{**wire(viewer),'native':'901','action':'cancel','proof':{**proof,'action':'cancel'}}).json()
    assert foreign.get('text')!='This request was cancelled. Nothing was changed.'
    assert agent_store.read('SELECT state FROM chat_action_intents')[0][0]=='draft'
    assert not restarts


def test_cancelled_turn_cannot_resume_reply_or_restart_after_maintenance(flow):
    store,person,_,signed,model,restarts,_,clock=flow
    _requested_card(model)
    card=_message(signed,person,'Restart Admin')
    _shown(signed,person,card)
    old=_turn(model)
    from chat.test_apply import wire
    signed('/internal/chat/proposal-decision',{**wire(person),'native':'901','action':'cancel'})
    import asyncio
    from services import agent_routing,accounts
    accounts.AccountStore()  # Reopen the persisted Core state as after a restart.
    asyncio.run(agent_routing._resumes())
    asyncio.run(agent_routing._timeouts())
    assert model.resumes==[]
    assert model.call('complete',old,messages=[],tools=[])=={'error':'stale_turn'}
    assert model.call('reply',old,reply_seq=99,kind='final',text='Restarting now')=={'error':'stale_turn'}
    assert agent_store.read('SELECT count(*) FROM agent_replies WHERE turn_id=? AND reply_seq=99',(old['turn_id'],))[0][0]==0
    assert not restarts


def test_cancel_after_expiry_preserves_expired_outcome(flow,monkeypatch):
    store,person,_,signed,model,restarts,_,clock=flow
    _requested_card(model)
    card=_message(signed,person,'Restart Admin')
    _shown(signed,person,card)
    from services import agent_cancellation
    monkeypatch.setattr(agent_cancellation,'_now',lambda:clock[0]+601)
    from chat.test_apply import wire
    response=signed('/internal/chat/proposal-decision',{**wire(person),'native':'901','action':'cancel'}).json()
    assert response['text']==agent_cancellation.EXPIRED
    assert agent_store.read('SELECT count(*) FROM agent_card_cancellations')[0][0]==0
    assert not restarts


@pytest.mark.parametrize('iteration',range(3))
def test_confirm_races_cancel_with_exactly_one_winner(flow,iteration):
    store,person,_,signed,model,restarts,_,clock=flow
    _requested_card(model)
    card=_message(signed,person,'Restart Admin')
    _shown(signed,person,card)
    from chat.test_apply import wire
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    barrier=Barrier(2)
    def decide(action):
        barrier.wait()
        return signed('/internal/chat/proposal-decision',{**wire(person),'native':'901','action':action}).json()
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes=list(pool.map(decide,['confirm','cancel']))
    _settle(clock)
    state=agent_store.read('SELECT state FROM chat_action_intents')[0][0]
    assert state in ('cancelled','done')
    assert restarts==([] if state=='cancelled' else ['admin_ui'])
    if state=='cancelled':
        assert _confirm(signed,person)['text']=='This request was cancelled. Nothing was changed.'
    else:
        result=agent_store.read('SELECT result FROM chat_action_intents')[0][0]
        assert outcomes[1]['text']==result


def test_proposal_cancel_settles_journal_and_stale_apply_is_fenced(flow,draft,monkeypatch):
    store,person,_,signed,model,restarts,_,clock=flow
    _,_,proof=draft
    from chat.test_apply import review,wire
    from services import agent_routing
    with monkeypatch.context() as setup:
        setup.setattr(agent_routing,'available',lambda *a:False)
        assert review(signed,wire(person),proof)['kind']=='card'
    def on_turn(turn):
        result=model.call('action',turn,name='proposal.apply',inputs={'id':proof['id']},declared_intent='action:proposal.apply')
        assert 'card' in result,result
        assert result['card']['state']=='prepared',result
    model.on_turn=on_turn
    card=_message(signed,person,'Apply the greeting change')
    assert {b['action'] for b in card['card']['buttons']}=={'apply','cancel'}
    _shown(signed,person,card)
    from chat.test_apply import wire
    cancelled=signed('/internal/chat/proposal-decision',{**wire(person),'native':'901','action':'cancel','proof':{**proof,'action':'cancel'}}).json()
    assert cancelled['text']=='This request was cancelled. Nothing was changed.'
    stale=signed('/internal/chat/proposal-decision',{**wire(person),'native':'901','action':'apply','proof':proof}).json()
    assert stale['text']=='This request was cancelled. Nothing was changed.'
    from assistant import proposals
    assert proposals.get(proof['id'])['state']=='rejected'
    from services.revisions import RevisionStore
    with RevisionStore()._connect() as db:
        assert db.execute("SELECT count(*) FROM config_revisions WHERE group_id=?",(proof['id'],)).fetchone()[0]==0


def test_subject_check_then_first_tool_action_declaration_is_not_late(agent):
    post,turn,_,_=agent
    from services.agent_request_safety import freeze,requested
    with agent_store.store().transaction() as db:
        db.execute('UPDATE agent_turns SET rounds=2 WHERE turn_id=?',(turn.turn_id,))
    freeze(turn,'action:service.restart')
    assert requested(turn,'service.restart')


def test_core_final_round_refuses_action_even_when_wrap_up_flag_is_false(agent):
    post,turn,_,_=agent
    with agent_store.store().transaction() as db:
        db.execute("UPDATE agent_turns SET rounds=6 WHERE turn_id=?",(turn.turn_id,))
    assert post('action',env(turn,name='service.restart',inputs={'service':'ai_engine'},
                             declared_intent='action:service.restart',wrap_up=False)).json()=={'error':'not_requested'}


def test_call_cancel_cancels_only_draft_and_settles_awaiting_turn(call_card,signed,tmp_path):
    store,owner,other,job,events,card,proof=call_card
    from services import chat_memory,agent_cancellation
    from api import agent_gateway
    conversation=chat_memory.snapshot(owner,owner.external_id).epoch
    old=agent_turns.admit_turn(owner,conversation,'call-request').turn
    agent_gateway._record_card(old,proof,'call.place',{})
    from chat.test_apply import wire
    response=signed('/internal/chat/proposal-decision',{**wire(owner),'native':'call-native','action':'cancel',
                                                       'proof':{**proof,'action':'cancel'}}).json()
    assert response['text']==agent_cancellation.CANCELLED
    assert job['state']=='cancelled' and events==[('cancel',)]
    assert agent_store.read('SELECT state FROM agent_turns WHERE turn_id=?',(old.turn_id,))[0][0]=='finished'
    assert signed('/internal/chat/proposal-decision',{**wire(owner),'native':'call-native','action':'confirm','proof':proof}).json()['text']==agent_cancellation.CANCELLED


def test_call_cancel_does_not_interrupt_already_executing_job(call_card,signed):
    store,owner,other,job,events,card,proof=call_card
    job['state']='running'
    from chat.test_apply import wire
    response=signed('/internal/chat/proposal-decision',{**wire(owner),'native':'call-native','action':'cancel',
                                                       'proof':{**proof,'action':'cancel'}}).json()
    assert 'already approved or finished' in response['text']
    assert job['state']=='running' and not events
    assert agent_store.read('SELECT count(*) FROM agent_card_cancellations')[0][0]==0


def test_call_cancel_crash_after_job_cas_recovers_accounts_settlement(call_card,signed,monkeypatch):
    store,owner,other,job,events,card,proof=call_card
    from services import agent_cancellation
    from chat.test_apply import wire
    finish=agent_cancellation._finish_turn_in
    with monkeypatch.context() as fail:
        def crash(*args):raise OSError('inert fault after job CAS')
        fail.setattr(agent_cancellation,'_finish_turn_in',crash)
        with pytest.raises(OSError):
            signed('/internal/chat/proposal-decision',{**wire(owner),'native':'call-native','action':'cancel',
                                                      'proof':{**proof,'action':'cancel'}})
    assert job['state']=='cancelled'
    assert agent_store.read('SELECT state FROM chat_action_intents')[0][0]=='draft'
    import asyncio
    asyncio.run(agent_cancellation.deliver_cancels())
    assert agent_store.read('SELECT state FROM chat_action_intents')[0][0]=='cancelled'
    assert events==[('cancel',)]


def test_proposal_tombstone_fences_approval_during_crash_gap(flow,draft,monkeypatch):
    store,person,_,signed,model,restarts,_,clock=flow
    _,_,proof=draft
    from chat.test_apply import review,wire
    from services import agent_routing,agent_cancellation
    with monkeypatch.context() as setup:
        setup.setattr(agent_routing,'available',lambda *a:False)
        card=review(signed,wire(person),proof)
    _shown(signed,person,card)
    with monkeypatch.context() as crash:
        def fail(*args):raise OSError('inert accounts/journal fault')
        crash.setattr(agent_cancellation,'_settle_proposal',fail)
        with pytest.raises(OSError):
            signed('/internal/chat/proposal-decision',{**wire(person),'native':'901','action':'cancel',
                                                       'proof':{**proof,'action':'cancel'}})
    from assistant import proposals
    assert proposals.get(proof['id'])['state']=='pending'
    from api.proposals import approve_proof,Proof
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as denied:
        approve_proof(proof['id'],Proof(version=proof['version'],content_hash=proof['hash']),person.on_behalf_of)
    assert denied.value.detail=='cancelled'
    assert agent_store.read('SELECT settled FROM agent_card_cancellations')[0][0]==0
    import asyncio
    asyncio.run(agent_cancellation.deliver_cancels())
    assert proposals.get(proof['id'])['state']=='rejected'
    assert agent_store.read('SELECT settled FROM agent_card_cancellations')[0][0]==1


def test_declining_still_allowed_when_action_master_is_disabled(flow):
    store,person,_,signed,model,restarts,_,clock=flow
    _requested_card(model)
    card=_message(signed,person,'Restart Admin')
    _shown(signed,person,card)
    with store.transaction() as db:
        db.execute('UPDATE chat_action_master SET enabled=0 WHERE id=1')
    from chat.test_apply import wire
    response=signed('/internal/chat/proposal-decision',{**wire(person),'native':'901','action':'cancel'}).json()
    assert response['text']=='This request was cancelled. Nothing was changed.'
    assert not restarts


def test_schema_48_upgrade_is_additive_and_missing_declaration_fails_closed(agent):
    post,turn,person,_=agent
    from services.accounts import AccountStore
    with agent_store.store().transaction() as db:
        db.execute('DELETE FROM schema_migrations WHERE version=49')
        db.execute('PRAGMA user_version=48')
        # Simulate the pre-slice turn layout, retaining all existing audit and turn rows.
        db.execute('ALTER TABLE agent_turns DROP COLUMN declared_intent')
        db.execute('ALTER TABLE agent_turns DROP COLUMN wrap_up')
        db.execute('DROP TABLE agent_card_cancellations')
        db.execute('DROP TABLE agent_cancel_outbox')
    AccountStore()
    from services.accounts import _SCHEMA_VERSION
    assert agent_store.read('PRAGMA user_version')[0][0]==_SCHEMA_VERSION
    assert agent_store.read('SELECT turn_id FROM agent_turns WHERE turn_id=?',(turn.turn_id,))[0][0]==turn.turn_id
    assert post('tool',env(turn,name='call_stats',arguments={})).status_code==200
    assert post('action',env(turn,name='service.restart',inputs={'service':'ai_engine'})).json()=={'error':'not_requested'}
