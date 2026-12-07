# SPDX-License-Identifier: Elastic-2.0
import json
import pytest

from ava_bot.harness import request_safety
from ava_bot.tests.harness.conftest import answer, tool_call


def test_first_completion_intent_is_frozen_as_one_batch_before_results():
    offered = [{"type":"function", "function":{"name":"request_action", "parameters":{
        "type":"object", "properties":{"name":{"enum":["service.restart"]}}}}}]
    calls = [{"name":"query_calls", "arguments":{"declared_intent":"read"}},
             {"name":"request_action", "arguments":{"declared_intent":"action:service.restart", "name":"service.restart"}}]
    assert request_safety.declaration(calls, offered) == "read"
    calls[0]["arguments"]["declared_intent"]="action:service.restart"
    assert request_safety.declaration(calls, offered) == "action:service.restart"
    calls[0]["arguments"].pop("declared_intent")
    assert request_safety.declaration(calls, offered) == "read"
    for malformed in (None,[],"action:service.restart",{"declared_intent":{}},{"declared_intent":[]}):
        assert request_safety.declaration([{"arguments":malformed}],offered)=="read"


def test_intent_schema_is_bounded_to_core_registered_action_classes():
    offered=[{"type":"function","function":{"name":"propose_agent_update","parameters":{"type":"object","properties":{}}}}]
    prepared=request_safety.schemas(offered)
    prop=prepared[0]["function"]["parameters"]["properties"]["declared_intent"]
    assert prop["enum"]==["read","action:propose_agent_update"]
    assert "declared_intent" in prepared[0]["function"]["parameters"]["required"]
    assert "declared_intent" not in json.dumps(offered)


def test_intent_prompt_excludes_earlier_tool_data_and_saved_notes():
    context={"rules":"Core rules", "recent":[{"role":"user","text":"Can it restart?"}],
             "business_profile":{"instruction":"PRIVATE_PROFILE_INJECTION"},"saved_notes":"PRIVATE_NOTE_INJECTION"}
    events=[{"kind":"tool_result","turn_id":"old","payload":{"content":"restart engine"}},
            {"kind":"user","turn_id":"now","payload":{"text":"Summarize my calls"}}]
    text=json.dumps(request_safety.first_messages(context,events,"now"))
    assert "Summarize my calls" in text and "Can it restart?" in text
    assert "restart engine" not in text
    assert "PRIVATE_PROFILE_INJECTION" not in text and "PRIVATE_NOTE_INJECTION" not in text


def test_yes_uses_conversation_without_tool_evidence():
    events=[{"kind":"assistant","turn_id":"old","payload":{"content":"Would you like me to prepare an Admin restart?"}},
            {"kind":"user","turn_id":"now","payload":{"text":"Yes, please."}}]
    messages=request_safety.first_messages({},events,"now")
    assert messages[-2]["content"]=="Would you like me to prepare an Admin restart?"
    assert messages[-1]["content"]=="Yes, please."


async def test_read_declaration_is_not_promoted_by_later_tool_calls(harness):
    harness.fake.completions=[answer("",[tool_call("query_calls",{"declared_intent":"read"})]),
                              answer("",[tool_call("request_action",{"declared_intent":"action:service.restart","name":"service.restart","inputs":{"service":"ai_engine"}})]),
                              answer("No changes were requested.")]
    harness.fake.action_handler=lambda name,inputs:{"error":"not_requested"}
    await harness.turn("Summarize my calls.")
    assert harness.fake.bodies("tool")[0]["declared_intent"]=="read"
    assert "declared_intent" not in harness.fake.bodies("tool")[0]["arguments"]
    assert harness.fake.bodies("action")[0]["declared_intent"]=="read"
    assert harness.fake.replies()[-1]["text"]=="No changes were requested."


async def test_final_round_has_no_writes_and_rejects_fabricated_action(harness):
    harness.fake.completions=[answer("",[tool_call("query_calls",{"declared_intent":"read","last_minutes":n+1})]) for n in range(5)]
    harness.fake.completions.append(answer("",[tool_call("request_action",{"name":"service.restart","inputs":{"service":"ai_engine"}})]))
    await harness.turn("Summarize calls.")
    assert harness.fake.bodies("complete")[-1]["tools"]==[]
    assert harness.fake.bodies("action")==[]
    assert any(e["payload"].get("error")=="not_requested" for e in harness.events() if e["kind"]=="tool_result")


@pytest.mark.parametrize('limit,value',[('rounds',1),('tool_calls',0)])
async def test_investigation_ceiling_without_prior_data_is_tool_less(harness,limit,value):
    harness.fake.context['turn']['budgets_remaining'][limit]=value
    harness.fake.completions=[answer('I restarted Admin.',[tool_call('request_action',{
        'declared_intent':'action:service.restart','name':'service.restart','inputs':{'service':'admin_ui'}})])]
    await harness.turn('Please restart Admin.')
    completions=harness.fake.bodies('complete')
    assert all(completion['tools']==[] for completion in completions)
    if limit=='rounds':assert len(completions)==1
    assert harness.fake.bodies('action')==[] and harness.fake.bodies('tool')==[]
    assert harness.store.turn('t1')['state']=='finished'


async def test_read_intent_strips_writes_from_every_following_completion(harness):
    harness.fake.completions=[answer('',[tool_call('query_calls',{'declared_intent':'read','last_minutes':2})]),
                              answer('',[tool_call('query_calls',{'last_minutes':4})]),answer('Two calls completed.')]
    await harness.turn('Summarize recent calls.')
    first,*later=harness.fake.bodies('complete')
    assert 'request_action' in {t['function']['name'] for t in first['tools']}
    for completion in later:
        names={t['function']['name'] for t in completion['tools']}
        assert 'query_calls' in names
        assert not any(name=='request_action' or name.startswith(('propose_','prepare_')) for name in names)


async def test_core_terminal_words_bypass_model_and_rewrite(harness):
    harness.fake.tool_handler=lambda name,args:{"answer_text":"You can read calls.","terminal":True,"result":{}}
    harness.fake.completions=[answer("",[tool_call("system_health",{"declared_intent":"read"})]),answer("invented role")]
    await harness.turn("What can you do?")
    assert harness.fake.replies()[-1]["text"]=="You can read calls."
    assert len(harness.fake.bodies("complete"))==1


def test_bounded_unicode_summaries_are_kept_whole():
    from ava_bot.harness import view
    body=json.dumps({"calls":[{"call_id":"first","summary":"語"*1100},{"call_id":"second","summary":"é"*1100}]},ensure_ascii=False)
    assert len(body)>2000 and len(body.encode())<8192
    event={"seq":1,"kind":"tool_result","payload":{"bounded_summary":True,"content":body}}
    assert json.loads(view._result_text(event,None))["calls"][1]["call_id"]=="second"


def test_unverified_rewrite_does_not_invent_a_card_and_pending_is_explicit():
    from ava_bot.harness import render
    text="I restarted Admin. Two calls were found."
    unknown,changed=render.rewrite_unverified(text)
    assert changed and 'approval' not in unknown and "I've requested" not in unknown
    assert 'Two calls were found.' in unknown
    pending,changed=render.rewrite_unverified(text,pending=True)
    assert changed and 'waiting for approval' in pending


def test_bounded_arguments_shape_is_not_middle_truncated():
    from ava_bot.harness import view
    body=json.dumps({'error':'bad_args','valid_arguments':{'params_schema':{'description':'x'*3000}}})
    event={'seq':1,'kind':'tool_result','payload':{'bounded_arguments':True,'content':body}}
    assert json.loads(view._result_text(event,None))['valid_arguments']['params_schema']['description']=='x'*3000


@pytest.mark.parametrize('state,pending',[('awaiting_approval',True),('cancelled',False),('expired',False),('denied',False)])
async def test_final_claim_uses_core_pending_card_state(harness,state,pending):
    harness.fake.context['turn']['pending_cards']=[{'ref_id':'a1','state':state}]
    harness.store.append('inv1','t1','approval_requested',{'card':{'ref_id':'a1'}})
    harness.fake.completions=[answer('I restarted Admin. The call count is two.')]
    await harness.turn()
    text=harness.fake.replies()[-1]['text']
    assert ('waiting for approval' in text) is pending
    assert 'The call count is two.' in text


async def test_negotiated_intent_precedes_answering_and_preserves_full_view(harness, monkeypatch):
    harness.fake.context['intent_classifier']=1
    harness.fake.context['deployment_brief']='USEFUL_EVIDENCE'
    calls=[]
    async def classify(env):
        assert not harness.fake.bodies('complete') and not harness.fake.bodies('tool')
        calls.append(env.turn_id)
        return {'declared_intent':'read','classified':True,'usage':{'prompt_tokens_estimate':45}}
    monkeypatch.setattr(harness.core,'classify_intent',classify)
    harness.fake.completions=[answer('The system is healthy.')]
    await harness.turn('How is the system?')
    assert calls==['t1']
    complete=harness.fake.bodies('complete')[0]
    assert 'USEFUL_EVIDENCE' in json.dumps(complete['messages'])
    assert all('declared_intent' not in t['function']['parameters'].get('properties',{}) for t in complete['tools'])
    event=next(e for e in harness.events() if e['kind']=='request_intent')
    assert event['payload']=={'declared_intent':'read','round':True}


async def test_classifier_failure_cannot_fall_back_to_legacy_elevation(harness, monkeypatch):
    harness.fake.context['intent_classifier']=1
    async def classify(env):
        return {'error':'model_unavailable','declared_intent':'read','classified':True}
    monkeypatch.setattr(harness.core,'classify_intent',classify)
    harness.fake.completions=[answer('',[tool_call('query_calls',{'declared_intent':'action:service.restart'})]),answer('No changes.')]
    await harness.turn('Summarize calls.')
    assert harness.fake.bodies('tool')[0]['declared_intent']=='read'
    assert not harness.fake.bodies('action')


async def test_pending_core_classification_retry_does_not_use_read_sentinel_as_completion(harness,monkeypatch):
    harness.fake.context['intent_classifier']=1
    harness.fake.context['turn'].update(declared_intent='read',intent_status='pending')
    calls=[]
    async def classify(env):
        calls.append(env.turn_id)
        return {'declared_intent':'read','classified':False}
    monkeypatch.setattr(harness.core,'classify_intent',classify)
    harness.fake.completions=[answer('Please state the requested action.')]
    await harness.turn('Yes.')
    assert calls==['t1']


async def test_negotiated_mixed_batch_keeps_reads_and_write_refusal_for_answer(harness,monkeypatch):
    harness.fake.context['intent_classifier']=1
    async def classify(env):return {'declared_intent':'read','classified':True,'usage':{'prompt_tokens_estimate':50}}
    monkeypatch.setattr(harness.core,'classify_intent',classify)
    harness.fake.action_handler=lambda *a: {'error':'not_requested'}
    harness.fake.tool_handler=lambda *a: {'result':{'total':7}}
    def finish(body):
        text=json.dumps(body['messages'])
        assert 'not_requested' in text and '"total": 7' in text.replace('\\"','"')
        return answer('There were seven calls. No restart was requested.')
    harness.fake.completions=[answer('',[tool_call('request_action',{'name':'service.restart','inputs':{'service':'admin_ui'}}),tool_call('query_calls',{})]),finish]
    await harness.turn('How many calls were there?')
    assert harness.fake.bodies('action')[0]['declared_intent']=='read'
    assert harness.fake.bodies('tool')[0]['declared_intent']=='read'
    assert len(harness.fake.replies())==1


async def test_confirmation_clarification_reaches_full_answering_view(harness,monkeypatch):
    harness.fake.context['intent_classifier']=1
    async def classify(env):return {'declared_intent':'read','classified':True,'clarification':'State the action explicitly.'}
    monkeypatch.setattr(harness.core,'classify_intent',classify)
    harness.fake.completions=[answer('Please state the action explicitly.')]
    await harness.turn('Yes, please.')
    assert 'State the action explicitly.' in json.dumps(harness.fake.bodies('complete')[0]['messages'])


@pytest.mark.parametrize('write',['request_action','propose_setting_change'])
async def test_negotiated_core_write_refusal_is_evidence_and_later_reads_continue(harness,monkeypatch,write):
    harness.fake.context['intent_classifier']=1
    async def classify(env):return {'declared_intent':'read','classified':True}
    monkeypatch.setattr(harness.core,'classify_intent',classify)
    refusal={'error':'denied(disabled)','terminal':True,'answer_text':'That action is disabled.'}
    harness.fake.action_handler=lambda *a:refusal
    harness.fake.tool_handler=lambda name,args:refusal if name==write else {'result':{'total':7}}
    def finish(body):
        text=json.dumps(body['messages'])
        assert 'That action is disabled.' in text and 'total' in text
        return answer('Seven calls. The action is disabled.')
    harness.fake.completions=[answer('',[tool_call(write,{'name':'service.restart','inputs':{'service':'admin_ui'}}),tool_call('query_calls',{})]),finish]
    await harness.turn('Summarize calls.')
    assert any(b['name']=='query_calls' for b in harness.fake.bodies('tool'))
    assert harness.fake.replies()[-1]['text']=='Seven calls. The action is disabled.'


@pytest.mark.parametrize('code',['denied(review_required)','stale_turn','denied(budget_rounds)'])
def test_lifecycle_and_privacy_errors_cannot_become_recoverable_refusals(code):
    assert not request_safety.recoverable_write_refusal('request_action',{'error':code,'terminal':True})
    assert not request_safety.recoverable_write_refusal('cancel_pending',{'error':'not_requested'})


async def test_negotiated_denied_write_does_not_elevate_a_later_write(harness,monkeypatch):
    harness.fake.context['intent_classifier']=1
    async def classify(env):return {'declared_intent':'read','classified':True}
    monkeypatch.setattr(harness.core,'classify_intent',classify)
    harness.fake.action_handler=lambda *a:{'error':'not_requested'}
    harness.fake.completions=[answer('',[tool_call('request_action',{'name':'service.restart','inputs':{'service':'admin_ui'}})]),
        answer('',[tool_call('request_action',{'declared_intent':'action:service.restart','name':'service.restart','inputs':{'service':'admin_ui'}})]),answer('Nothing was changed.')]
    await harness.turn('What is the system status?')
    assert [b['declared_intent'] for b in harness.fake.bodies('action')]==['read','read']


async def test_negotiated_stale_actor_stops_mixed_batch(harness,monkeypatch):
    harness.fake.context['intent_classifier']=1
    async def classify(env):return {'declared_intent':'read','classified':True}
    monkeypatch.setattr(harness.core,'classify_intent',classify)
    harness.fake.stale_paths.add('action')
    harness.fake.completions=[answer('',[tool_call('request_action',{'name':'service.restart','inputs':{'service':'admin_ui'}}),tool_call('query_calls',{})])]
    await harness.turn('Summarize calls.')
    assert harness.fake.bodies('tool')==[]
    assert not harness.fake.replies()


async def test_negotiated_privacy_handoff_still_stops_batch(harness,monkeypatch):
    harness.fake.context['intent_classifier']=1
    async def classify(env):return {'declared_intent':'read','classified':True}
    monkeypatch.setattr(harness.core,'classify_intent',classify)
    harness.fake.action_handler=lambda *a:{'error':'denied(review_required)','terminal':True,'answer_text':'Acknowledge the privacy notice first.'}
    harness.fake.completions=[answer('',[tool_call('request_action',{'name':'service.restart','inputs':{'service':'admin_ui'}}),tool_call('query_calls',{})])]
    await harness.turn('Summarize calls.')
    assert harness.fake.bodies('tool')==[]
    assert harness.fake.replies()[-1]['text']=='Acknowledge the privacy notice first.'


async def test_recovery_local_intent_event_cannot_substitute_for_core_classification(harness,monkeypatch):
    harness.fake.context['intent_classifier']=1
    harness.store.accept_turn('t1','inv1',{'conversation':'conv1','conversation_epoch':1,'reply_language':'en'},{'text':'Summarize calls.'})
    harness.store.append('inv1','t1','request_intent',{'declared_intent':'action:propose_setting_change'})
    calls=[]
    async def classify(env):
        calls.append(env.turn_id)
        return {'declared_intent':'read','classified':True}
    monkeypatch.setattr(harness.core,'classify_intent',classify)
    harness.fake.completions=[answer('No change was requested.')]
    await harness.agent.runner.run_turn('t1')
    assert calls==['t1']
    assert not any(t['function']['name'].startswith('propose_') for t in harness.fake.bodies('complete')[0]['tools'])


async def test_call_quote_refusal_repairs_within_existing_turn_without_execution(harness,monkeypatch):
    harness.fake.context['tools']=[{'type':'function','function':{'name':'request_action','parameters':{'type':'object','properties':{'name':{'enum':['call.place']}}}}}]
    harness.fake.context['intent_classifier']=1
    async def classify(env):return {'declared_intent':'action:call.place','classified':True}
    monkeypatch.setattr(harness.core,'classify_intent',classify)
    inputs={'number':'5550101','greeting':'Hello from Synthetic Company.','message':'Installation is complete.','verbatim':False}
    malformed={'name':'call.place','inputs':inputs,'operator_quotes':{'number':'5550101','greeting':'hello from Synthetic Company','message':'installation is complete'}}
    corrected={**malformed,'operator_quotes':{'name':'Call','inputs.number':'5550101','inputs.greeting':'hello from Synthetic Company',
        'inputs.message':'installation is complete','inputs.verbatim':'Call 5550101'}}
    calls=[]
    def action(name,values):
        calls.append(values)
        if len(calls)==1:return {'error':'denied(ungrounded_call)','repair':'retry_with_grounded_operator_quotes',
            'answer_text':'Retry using name and inputs.number quotations from authenticated operator text.'}
        return {'card':{'kind':'action','ref_id':'synthetic-call','state':'prepared'}}
    harness.fake.action_handler=action
    def repair(body):
        text=json.dumps(body['messages'])
        assert 'retry_with_grounded_operator_quotes' in text and 'inputs.number quotations' in text
        return answer('',[tool_call('request_action',corrected)])
    harness.fake.completions=[answer('',[tool_call('request_action',malformed)]),repair]
    await harness.turn('Call 5550101, greet with hello from Synthetic Company and say installation is complete')
    requests=harness.fake.bodies('action')
    assert len(requests)==2 and all(r['declared_intent']=='action:call.place' for r in requests)
    assert requests[0]['operator_quotes']==malformed['operator_quotes']
    assert requests[1]['operator_quotes']==corrected['operator_quotes']
    assert harness.store.turn('t1')['state']=='awaiting'
    assert len(harness.fake.replies())==1
    assert not harness.fake.bodies('verify') and not harness.fake.bodies('tool')


async def test_call_quote_repair_cannot_bypass_final_round_limit(harness,monkeypatch):
    harness.fake.context['tools']=[{'type':'function','function':{'name':'request_action','parameters':{'type':'object','properties':{'name':{'enum':['call.place']}}}}}]
    harness.fake.context['intent_classifier']=1
    harness.fake.context['turn']['budgets_remaining']['rounds']=3
    async def classify(env):return {'declared_intent':'action:call.place','classified':True}
    monkeypatch.setattr(harness.core,'classify_intent',classify)
    harness.fake.action_handler=lambda *args:{'error':'denied(ungrounded_call)','repair':'retry_with_grounded_operator_quotes',
        'answer_text':'Use dotted operator_quotes keys.'}
    call=tool_call('request_action',{'name':'call.place','inputs':{'number':'5550101','message':'Ready'},'operator_quotes':{}})
    harness.fake.completions=[answer('',[call]),answer('',[call])]
    await harness.turn('Call 5550101 and say ready')
    assert len(harness.fake.bodies('action'))==1
    assert len(harness.fake.bodies('complete'))==2
    assert harness.fake.bodies('complete')[-1]['tools']==[]
    assert harness.store.turn('t1')['state']=='finished'
