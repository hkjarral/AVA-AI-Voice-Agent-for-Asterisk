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
