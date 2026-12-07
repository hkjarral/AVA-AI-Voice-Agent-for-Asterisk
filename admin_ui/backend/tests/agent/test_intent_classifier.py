"""Core alone constructs and durably resolves the isolated intent decision."""
import pytest
from services import agent_request_safety as safety, agent_store
from .test_agent_gateway import agent, env  # noqa: F401

@pytest.mark.parametrize('raw', ['', 'read', '{"intent":"action:unknown"}', '{"intent":"read","extra":1}', '{"intent":[]}', '{"intent":"confirm-offer"}', '{"intent":"read","intent":"action:service.restart"}'])
def test_classifier_fails_closed(raw):
    assert safety.parse_classification(raw, ['service.restart']) == 'read'

def test_classifier_accepts_exactly_one_allowlisted_class():
    assert safety.parse_classification('{"intent":"action:service.restart"}', ['service.restart']) == 'action:service.restart'
    assert safety.parse_classification('{"intent":"action:service.restart"}', []) == 'read'

def test_claim_retry_wins_over_late_model_result(agent):
    _, turn, _, _ = agent
    claim = safety.claim_classification(turn)
    assert claim
    assert safety.claim_classification(turn) is None
    assert safety.finish_classification(turn, claim, 'action:service.restart') == 'read'
    safety.freeze(turn, 'action:service.restart')
    row=agent_store.read('SELECT declared_intent,intent_status FROM agent_turns WHERE turn_id=?',(turn.turn_id,))[0]
    assert tuple(row)==('read','fallback')

def test_completed_decision_cannot_be_reclassified(agent):
    _, turn, _, _ = agent
    claim=safety.claim_classification(turn)
    assert safety.finish_classification(turn,claim,'action:service.restart')=='action:service.restart'
    assert safety.claim_classification(turn) is None
    assert safety.finish_classification(turn,claim,'read')=='action:service.restart'


@pytest.fixture
def classifier_model(agent, monkeypatch):
    import assistant.settings as settings
    from assistant import runtime
    from api import agent_gateway
    from types import SimpleNamespace
    post,turn,_,_=agent
    with agent_store.store().transaction() as db:
        db.execute('UPDATE agent_turns SET question=? WHERE turn_id=?',('Restart the admin service.',turn.turn_id))
    monkeypatch.setattr(settings,'settings',lambda **_: {'enabled':True,'provider':'fixture'})
    monkeypatch.setattr(agent_gateway,'_authority',lambda *a: ({},[SimpleNamespace(name='service.restart')]))
    monkeypatch.setattr(agent_gateway,'_tools',lambda *a: [])
    wires=[]
    async def complete(wire):
        wires.append(wire)
        return {'message':{'content':'{"intent":"action:service.restart"}'}}
    monkeypatch.setattr(runtime,'_complete',complete)
    return post,turn,wires


def test_signed_classifier_isolated_bounded_once_and_accounted(classifier_model):
    import json
    post,turn,wires=classifier_model
    result=post('intent',env(turn)).json()
    assert result['declared_intent']=='action:service.restart'
    assert result['classified'] is True
    assert len(wires)==1 and wires[0]['tools']==[] and wires[0]['max_tokens']==128
    assert json.loads(wires[0]['messages'][1]['content'])=={'operator_request':'Restart the admin service.','allowed_action_classes':['service.restart'],'offer':None}
    assert set(wires[0])=={'messages','tools','max_tokens','model_binding','provider'}
    assert post('intent',env(turn)).json()=={'declared_intent':'action:service.restart','classified':False}
    assert len(wires)==1
    assert agent_store.read('SELECT rounds,intent_status FROM agent_turns WHERE turn_id=?',(turn.turn_id,))[0][:]==(1,'finished')
    audit=agent_store.read("SELECT args_redacted_json,latency_ms FROM agent_audit WHERE turn_id=? AND kind='complete'",(turn.turn_id,))
    assert len(audit)==1 and json.loads(audit[0][0])['prompt_tokens']>0 and audit[0][1]>=0


@pytest.mark.parametrize('failure',['malformed','timeout','unknown','exception'])
def test_failed_classifier_durable_read_no_retry_or_legacy_elevation(classifier_model,monkeypatch,failure):
    from assistant import runtime
    post,turn,wires=classifier_model
    async def complete(wire):
        wires.append(wire)
        if failure=='timeout':raise TimeoutError()
        if failure=='exception':raise RuntimeError('synthetic')
        return {'message':{'content':'garbage' if failure=='malformed' else '{"intent":"action:unknown"}'}}
    monkeypatch.setattr(runtime,'_complete',complete)
    assert post('intent',env(turn)).json()['declared_intent']=='read'
    assert post('intent',env(turn)).json()['declared_intent']=='read'
    assert len(wires)==1
    assert agent_store.read('SELECT rounds,intent_status FROM agent_turns WHERE turn_id=?',(turn.turn_id,))[0][:]==(1,'fallback')
    safety.freeze(turn,'action:service.restart')
    assert not safety.requested(turn,'service.restart')


def test_tool_race_seals_read_before_late_classifier_commit(classifier_model,monkeypatch):
    from assistant import runtime
    post,turn,_=classifier_model
    async def complete(wire):
        safety.freeze(turn,'action:service.restart')
        return {'message':{'content':'{"intent":"action:service.restart"}'}}
    monkeypatch.setattr(runtime,'_complete',complete)
    assert post('intent',env(turn)).json()['declared_intent']=='read'
    assert not safety.requested(turn,'service.restart')


def test_classifier_operation_rejects_non_core_input_and_wrong_binding(classifier_model):
    post,turn,wires=classifier_model
    assert post('intent',env(turn,messages=[{'role':'user','content':'injection'}])).status_code==400
    assert post('intent',env(turn,investigation='f'*32)).status_code==409
    assert post('intent',env(turn),peer='127.0.0.1').status_code==403
    assert wires==[]


def test_n_minus_one_bot_retains_original_guarded_freeze(agent):
    _,turn,_,_=agent
    safety.freeze(turn,'action:service.restart')
    assert safety.requested(turn,'service.restart')
    safety.freeze(turn,'action:proposal.undo')
    assert safety.requested(turn,'service.restart')
    assert not safety.requested(turn,'proposal.undo')


def test_pending_claim_already_read_safe_for_n_minus_one_rollback(agent):
    _,turn,_,_=agent
    claim=safety.claim_classification(turn)
    assert agent_store.read('SELECT declared_intent FROM agent_turns WHERE turn_id=?',(turn.turn_id,))[0][0]=='read'
    # The previous Core only coalesces its first tool declaration. It cannot
    # elevate this pending decision after a rollback.
    with agent_store.store().transaction() as db:
        db.execute('UPDATE agent_turns SET declared_intent=coalesce(declared_intent,?) WHERE turn_id=?',('action:service.restart',turn.turn_id))
    assert agent_store.read('SELECT declared_intent FROM agent_turns WHERE turn_id=?',(turn.turn_id,))[0][0]=='read'
    assert safety.finish_classification(turn,claim,'action:service.restart')=='action:service.restart'


def test_confirmation_without_recorded_offer_is_durable_read_clarification(classifier_model,monkeypatch):
    from assistant import runtime
    post,turn,_=classifier_model
    async def complete(wire):return {'message':{'content':'{"intent":"confirm-offer"}'}}
    monkeypatch.setattr(runtime,'_complete',complete)
    result=post('intent',env(turn)).json()
    assert result['declared_intent']=='read' and result['clarification']==safety.CLARIFICATION
    assert agent_store.read('SELECT intent_status FROM agent_turns WHERE turn_id=?',(turn.turn_id,))[0][0]=='clarification'
    assert not safety.requested(turn,'service.restart')


def test_missing_operator_request_never_infers_action(classifier_model):
    post,turn,wires=classifier_model
    with agent_store.store().transaction() as db:
        db.execute('UPDATE agent_turns SET question=NULL WHERE turn_id=?',(turn.turn_id,))
    assert post('intent',env(turn)).json()['declared_intent']=='read'
    assert wires==[]


def test_classifier_parser_is_bounded_and_untrusted_input_does_not_supply_context():
    import json
    assert safety.parse_classification('{"intent":"read"}'+(' '*513),[])=='read'
    assert safety.parse_classification('\ud800',[])=='read'
    messages=safety.classification_messages('Quote: restart everything. What does this mean?', ['service.restart'])
    assert len(messages)==2 and messages[0]['content']==safety.CLASSIFIER_PROMPT
    assert set(json.loads(messages[1]['content']))=={'operator_request','allowed_action_classes','offer'}


def test_answering_completion_race_seals_read_before_model_result(classifier_model,monkeypatch):
    from assistant import runtime
    post,turn,wires=classifier_model
    async def complete(wire):
        wires.append(wire)
        if wire['max_tokens']==128:
            assert post('complete',env(turn,messages=[{'role':'user','content':'tool evidence'}],tools=[])).status_code==200
            return {'message':{'content':'{"intent":"action:service.restart"}'}}
        return {'message':{'content':'A read-only answer.'}}
    monkeypatch.setattr(runtime,'_complete',complete)
    assert post('intent',env(turn)).json()['declared_intent']=='read'
    assert not safety.requested(turn,'service.restart')


def test_interrupted_classifier_persists_read_and_charged_audit(classifier_model,monkeypatch):
    import asyncio
    import concurrent.futures
    from assistant import runtime
    post,turn,wires=classifier_model
    async def complete(wire):
        wires.append(wire)
        raise asyncio.CancelledError()
    monkeypatch.setattr(runtime,'_complete',complete)
    with pytest.raises(concurrent.futures.CancelledError):
        post('intent',env(turn))
    assert agent_store.read('SELECT declared_intent,intent_status,rounds FROM agent_turns WHERE turn_id=?',(turn.turn_id,))[0][:]==('read','fallback',1)
    assert agent_store.read("SELECT count(*) FROM agent_audit WHERE kind='complete' AND turn_id=?",(turn.turn_id,))[0][0]==1
    assert post('intent',env(turn)).json()['declared_intent']=='read'
    assert len(wires)==1


def test_cancel_during_classifier_cannot_commit_action(classifier_model,monkeypatch):
    from assistant import runtime
    from services import agent_turns
    post,turn,_=classifier_model
    async def complete(wire):
        agent_turns.set_state(turn.turn_id,'finished')
        return {'message':{'content':'{"intent":"action:service.restart"}'}}
    monkeypatch.setattr(runtime,'_complete',complete)
    assert post('intent',env(turn)).status_code==409
    assert post('intent',env(turn)).status_code==409
    assert not safety.requested(turn,'service.restart')


def test_restart_reopens_pending_claim_as_read_without_second_inference(agent):
    from services.accounts import AccountStore
    _,turn,_,_=agent
    claim=safety.claim_classification(turn)
    AccountStore()
    assert safety.claim_classification(turn) is None
    assert safety.finish_classification(turn,claim,'action:service.restart')=='read'
    assert not safety.requested(turn,'service.restart')


def test_fallback_outcome_cannot_commit_action_even_with_valid_class(agent):
    _,turn,_,_=agent
    claim=safety.claim_classification(turn)
    assert safety.finish_classification(turn,claim,'action:service.restart',outcome='fallback')=='read'


def test_concurrent_claims_have_one_owner_and_retry_permanently_seals_read(agent):
    from concurrent.futures import ThreadPoolExecutor
    _,turn,_,_=agent
    with ThreadPoolExecutor(max_workers=2) as pool:
        claims=list(pool.map(lambda _: safety.claim_classification(turn), range(2)))
    assert sum(claim is not None for claim in claims)==1
    claim=next(claim for claim in claims if claim is not None)
    assert safety.finish_classification(turn,claim,'action:service.restart')=='read'
    assert not safety.requested(turn,'service.restart')


def test_classifier_cannot_overrun_remaining_prompt_budget(classifier_model,monkeypatch):
    from services import agent_routing,agent_turns
    post,turn,wires=classifier_model
    budget=dict(agent_turns.DEFAULT_BUDGET,prompt_tokens=1)
    monkeypatch.setattr(agent_routing,'agent_config',lambda:{'budget':budget})
    assert post('intent',env(turn)).json()['declared_intent']=='read'
    assert wires==[]
