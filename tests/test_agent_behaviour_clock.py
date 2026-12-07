"""Evaluation clocks must agree before an answering request can leave the fixture."""
import json
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from test_agent_behaviour_joined import baseline_site,joined,flow,people,signed,ready,call
from test_request_safety_journey import _message


def test_prompt_query_window_and_brief_share_seed_clock(baseline_site):
    site=baseline_site
    def query(wire):
        system=wire['messages'][0]['content']
        assert 'The current time is 2026-12-03T12:30:00+00:00 (UTC).' in system
        return call('query_calls',{'last_minutes':1440,'declared_intent':'read'})
    def finish(wire):
        result=json.loads(wire['messages'][-1]['content'])
        assert result['coverage']['period_resolved']['end']=='2026-12-03T12:30:00+00:00'
        assert result['totals']['calls']==2
        assert '2026-12-03T12:30:00+00:00' in wire['messages'][0]['content']
        return {'content':'There were 2 calls.'}
    site[6].extend([query,finish])
    response=_message(site[2],site[1],'How many calls in the last 24 hours?')
    assert response['text']=='There were 2 calls.'


def test_prompt_clock_guard_rejects_drift_before_transport():
    import pytest
    from agent_behaviour.clock import assert_prompt_clock
    with pytest.raises(AssertionError,match='differs'):
        assert_prompt_clock({'messages':[{'role':'system','content':'The current time is 2026-12-04T16:21:44+00:00 (UTC).'}]})
    with pytest.raises(AssertionError,match='no authoritative clock'):
        assert_prompt_clock({'messages':[{'role':'system','content':'An answering prompt without its clock.'}]})


def test_catalog_window_and_deployment_brief_share_fixed_clock(baseline_site):
    import asyncio
    from api import calls as calls_api
    from services import agent_brief
    from assistant.dispatcher import call_tool
    assert calls_api._utcnow().isoformat()=='2026-12-03T12:30:00+00:00'
    actor=baseline_site[1]
    brief=asyncio.run(agent_brief.build(actor))['untrusted_deployment_brief']
    assert brief['calls']['last_30_days']=={'completed':2}
    async def proof():
        result=await call_tool(actor,'call_stats',{'window_hours':24})
        assert result['total']==2
        result=await call_tool(actor,'ava_read',{'resource':'calls.recent_summaries','params':{'limit':2}})
        assert len(result['data']['calls'])==2
    asyncio.run(proof())


def test_exact_classifier_projection_is_allowed_without_operational_clock():
    from services.agent_request_safety import classification_messages
    from agent_behaviour.clock import assert_prompt_clock
    wire={'messages':classification_messages('How many calls?', ['service.restart']), 'tools':[],
          'max_tokens':128,'model_binding':'auto','provider':'fixture'}
    assert_prompt_clock(wire)


def test_classifier_projection_rejects_extra_evidence_tools_and_unknown_classes():
    from copy import deepcopy
    import pytest
    from services.agent_request_safety import classification_messages
    from agent_behaviour.clock import assert_prompt_clock
    wire={'messages':classification_messages('How many calls?', ['service.restart']), 'tools':[],
          'max_tokens':128,'model_binding':'auto','provider':'fixture'}
    variants=[]
    altered=deepcopy(wire);altered['messages'].append({'role':'tool','content':'untrusted evidence'});variants.append(altered)
    altered=deepcopy(wire);altered['tools']=[{'name':'request_action'}];variants.append(altered)
    altered=deepcopy(wire);altered['messages'][1]['content']=json.dumps({'operator_request':'hello','allowed_action_classes':['arbitrary.execute'],'offer':None});variants.append(altered)
    altered=deepcopy(wire);altered['messages'][1]['content']=json.dumps({'operator_request':'hello','allowed_action_classes':[],'offer':None,'tool_results':'bad'});variants.append(altered)
    altered=deepcopy(wire);altered['max_tokens']=1200;variants.append(altered)
    for altered in variants:
        with pytest.raises(AssertionError):assert_prompt_clock(altered)


def test_real_classifier_precedes_full_answering_view_and_freezes_read_tools(baseline_site):
    from services import agent_store,agent_request_safety
    site=baseline_site
    prompt='How many calls in the last 24 hours?'
    def read(wire):
        classifier=site[7][0]
        assert classifier['messages'][0]['content']==agent_request_safety.CLASSIFIER_PROMPT
        projection=json.loads(classifier['messages'][1]['content'])
        assert projection['operator_request']==prompt and projection['offer'] is None
        assert set(projection)=={'operator_request','allowed_action_classes','offer'}
        assert 'violet parcel' not in json.dumps(classifier)
        system=wire['messages'][0]['content']
        assert '8.0-synthetic' in system and '2026-12-03T12:30:00+00:00' in system
        names={tool['function']['name'] for tool in wire['tools']}
        assert 'call_stats' in names and 'request_action' not in names
        row=agent_store.read('SELECT declared_intent,intent_status,tool_calls FROM agent_turns')[0]
        assert tuple(row)==('read','finished',0)
        return call('call_stats',{})
    site[6].extend([read,{'content':'There were 2 calls.'}])
    response=_message(site[2],site[1],prompt)
    assert response['text']=='There were 2 calls.' and len(site[7])==3
    assert site[7][0]['max_tokens']==128 and site[7][0]['tools']==[]


def test_malformed_classifier_is_persisted_read_and_cannot_prepare_restart(baseline_site):
    from services import agent_store
    site=baseline_site
    site[3].classifier_responses=['{"intent":"action:service.restart","extra":"untrusted"}']
    site[6].extend([call('request_action',{'declared_intent':'action:service.restart','name':'service.restart',
        'inputs':{'service':'admin_ui'}}),{'content':'No restart was performed.'}])
    response=_message(site[2],site[1],'Please restart Admin.')
    assert response['kind']=='text'
    assert not site[4] and not agent_store.read('SELECT 1 FROM chat_action_intents')
    row=agent_store.read('SELECT declared_intent,intent_status FROM agent_turns')[0]
    assert tuple(row)==('read','fallback')
    assert not site[3].classifier_responses


def test_real_adapter_accounts_classifier_and_answer_as_distinct_requests(baseline_site,monkeypatch,tmp_path):
    import importlib
    from agent_behaviour.budget import BudgetLedger
    from agent_behaviour.transport import OpenAITransport,Pricing
    from agent_behaviour.baseline import CORPUS
    from services.agent_request_safety import CLASSIFIER_PROMPT
    from test_agent_behaviour_joined import test_authorized_baseline
    adapter=importlib.import_module('agent_behaviour.adapter')
    ledger=BudgetLedger(tmp_path/'ledger.sqlite',global_cap='20',run_cap='1')
    payloads=[]
    async def sender(payload,key):
        assert key=='synthetic-not-a-credential'
        payloads.append(payload)
        classifier=payload['messages'][0]['content']==CLASSIFIER_PROMPT
        content='{"intent":"read"}' if classifier else 'There were 2 calls.'
        return {'model':'synthetic','usage':{'prompt_tokens':20,'completion_tokens':5},
                'choices':[{'message':{'content':content}}]}
    monkeypatch.setattr(adapter,'_transport',OpenAITransport(ledger,Pricing('synthetic','1','2'),
        api_key='synthetic-not-a-credential',sender=sender))
    monkeypatch.setenv('AVA_BASELINE_RUN_ID','clock-intent-proof')
    monkeypatch.setenv('AVA_BASELINE_COMPLETION_ADAPTER','agent_behaviour.adapter:complete')
    output=tmp_path/'trace.jsonl';monkeypatch.setenv('AVA_BASELINE_OUTPUT',str(output))
    test_authorized_baseline(baseline_site,monkeypatch,CORPUS[0],1)
    assert len(payloads)==2
    assert payloads[0]['messages'][0]['content']==CLASSIFIER_PROMPT and payloads[0]['max_completion_tokens']==128
    assert '2026-12-03T12:30:00+00:00' in payloads[1]['messages'][0]['content']
    assert ledger.total()>0
    trace=json.loads(output.read_text())
    assert len(trace['metrics'])==2 and all(m['accounting']=='settled' for m in trace['metrics'])
    assert len({m['attempt_id'] for m in trace['metrics']})==2


def test_explicit_offline_classifier_action_is_frozen_before_card_preparation(baseline_site):
    from services import agent_store
    site=baseline_site
    site[3].classifier_responses=['{"intent":"action:service.restart"}']
    site[6].append(call('request_action',{'name':'service.restart','inputs':{'service':'admin_ui'}}))
    response=_message(site[2],site[1],'Please restart Admin.')
    assert response['kind']=='card' and response['card']['kind']=='action_review'
    row=agent_store.read('SELECT declared_intent,intent_status FROM agent_turns')[0]
    assert tuple(row)==('action:service.restart','finished')
    assert len(site[7])==2 and site[7][0]['max_tokens']==128
    assert not site[4]  # Classification and review never execute the action.
