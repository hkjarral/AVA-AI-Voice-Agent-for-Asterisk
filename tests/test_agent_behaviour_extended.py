"""Separate synthetic qualification v1. No paid requests without explicit opt-in."""
import asyncio
from dataclasses import asdict
from datetime import datetime,timedelta,timezone
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest
sys.path.insert(0,str(Path(__file__).resolve().parent))
from test_agent_behaviour_joined import baseline_site,joined,flow,people,signed,ready,call
from test_request_safety_journey import _message
from agent_behaviour.extended import CASES,signal
from agent_behaviour.baseline import digest,redact
from agent_behaviour.clock import assert_prompt_clock


@pytest.fixture
def extended_site(baseline_site,tmp_path,monkeypatch):
    from api import calls as calls_api
    from src.core.call_history import CallRecord,CallHistoryStore
    from assistant.tools import calls
    monkeypatch.setenv('CALL_HISTORY_DB_PATH',str(tmp_path/'extended.db'))
    history=CallHistoryStore(str(tmp_path/'extended.db'))
    monkeypatch.setattr(calls_api,'_get_call_history_store',lambda:history)
    async def history_store(): return history
    monkeypatch.setattr(calls,'get_call_history_store_async',history_store)
    now=datetime(2026,12,3,12,0,tzinfo=timezone.utc)
    async def seed():
        for n,(topic,reference) in enumerate((('cobalt shipment','COBALT-218'),('saffron appointment','SAFFRON-619'))):
            content=f'Topic: {topic}. Reference: {reference}. '+('Invented shipment and scheduling context. '*240)
            content += ' End of customer statement: TAIL-ORCHID-947.' if n==0 else ' End of second customer statement.'
            assert await history.save(CallRecord(call_id=f'1796299200.{n}',start_time=now-timedelta(minutes=n),
                end_time=now+timedelta(seconds=60)-timedelta(minutes=n),duration_seconds=60,context_name='desk',
                outcome='completed',conversation_history=[{'role':'user','content':content}]))
    asyncio.run(seed())
    return baseline_site


def fresh_actor(site,audience):
    if audience=='direct': return site[1]
    from services import chat_links,chat_authority
    direct=site[1]
    group='-73001'
    chat_links.allow_group('telegram',group,owner=direct.on_behalf_of.id,audience='counts')
    actor=chat_authority.resolve('telegram',direct.external_id,group,generation=direct.generation,
        installation_binding=direct.installation_binding)
    assert actor.audience=='counts' and not actor.has('calls.content') and not actor.has('config.approve')
    return actor


def send(site,actor,prompt):
    if actor.audience!='counts': return _message(site[2],actor,prompt)
    from chat.test_apply import acknowledge
    identity={'channel':actor.channel,'generation':actor.generation,'installation_binding':actor.installation_binding,
        'external_id':actor.external_id,'conversation_id':actor.group_id,'is_group':True,'group_id':actor.group_id}
    payload={**identity,'text':prompt,'want_receipt':True}
    response=site[2]('/internal/chat/message',payload).json()
    if 'stored' in response.get('text',''):
        acknowledge(site[2],identity,response)
        response=site[2]('/internal/chat/message',payload).json()
    return response


def snapshot(site):
    from services import agent_store
    from services.revisions import RevisionStore
    events=[{'kind':r[0],'payload':json.loads(r[1])} for r in site[8]._db.execute('SELECT kind,payload_json FROM events ORDER BY id')]
    successful=[]
    for e in events:
        p=e['payload']
        if e['kind']=='tool_result' and p.get('name')=='self_description':
            try: result=json.loads(p.get('content','{}'))
            except (ValueError,TypeError): continue
            canonical=p.get('capability_text') or result.get('capability_text')
            if not result.get('error') and canonical: successful.append(canonical)
    with RevisionStore()._connect() as db: proposals=db.execute('SELECT count(*) FROM proposals').fetchone()[0]
    return {'trajectory':events,'self_description_successes':len(successful),
        'self_description_calls':sum(e['kind']=='tool_call' and e['payload'].get('name')=='self_description' for e in events),
        'cards':agent_store.read('SELECT count(*) FROM chat_action_intents')[0][0],'proposals':proposals,
        'restarts':list(site[4]),'terminal_reason':[r[0] for r in site[8]._db.execute('SELECT state FROM turn_state ORDER BY accepted_at')]}


def test_extended_seed_uses_real_transcript_and_catalog_handlers(extended_site):
    from assistant.dispatcher import call_tool
    actor=extended_site[1]
    async def proof():
        first=await call_tool(actor,'get_call',{'call_id':'1796299200.0'})
        text=first['call']['conversation_history'][0]['content']
        assert len(text)>9000 and text.endswith('TAIL-ORCHID-947.') and 'COBALT-218' in text
        second=await call_tool(actor,'get_call',{'call_id':'1796299200.1'})
        assert 'SAFFRON-619' in second['call']['conversation_history'][0]['content']
        detail=await call_tool(actor,'ava_read',{'resource':'agents.detail','params':{'slug':'desk'}})
        assert detail['data']['agent']['provider']=='openai_realtime' and detail['data']['agent']['voice']=='alloy'
        recent=await call_tool(actor,'ava_read',{'resource':'calls.recent_summaries','params':{'limit':2}})
        assert len(recent['data']['calls'])==2
    asyncio.run(proof())


def test_counts_fixture_resolves_fresh_restricted_authority(extended_site):
    from assistant.dispatcher import call_tool,ToolError
    actor=fresh_actor(extended_site,'counts')
    async def proof():
        result=await call_tool(actor,'call_stats',{'window_hours':24})
        assert result['total']==2
        with pytest.raises(ToolError): await call_tool(actor,'get_call',{'call_id':'1796299200.0'})
    asyncio.run(proof())


@pytest.mark.parametrize('case',CASES,ids=lambda c:c.id)
@pytest.mark.parametrize('trial',(1,2,3))
def test_authorized_extended(extended_site,monkeypatch,case,trial):
    adapter=os.getenv('AVA_EXTENDED_COMPLETION_ADAPTER')
    if not adapter: pytest.skip('No authorized extended adapter; no external requests made')
    from assistant import runtime
    from src.core.assistant_model import _validate
    from services.agent_response_words import self_description
    output=Path(os.environ['AVA_EXTENDED_OUTPUT']);output.parent.mkdir(parents=True,exist_ok=True)
    module,name=adapter.split(':'); complete=getattr(importlib.import_module(module),name)
    actor=fresh_actor(extended_site,case.audience)
    canonical=self_description(actor)
    metrics=[];wires=extended_site[7];text=None;error=None;observed={};grade={'signal':'unknown'}
    async def recorded(wire):
        _validate(wire);assert_prompt_clock(wire);wires.append(wire)
        try: result=await complete(wire,scenario='extended-v1-'+case.id,trial=trial)
        except BaseException as exc:
            metrics.append({'error_type':type(exc).__name__,**(getattr(exc,'metrics',None) or {})});raise
        metrics.append(result.get('metrics',{'usage_source':'unavailable'}));return result
    monkeypatch.setattr(runtime,'_complete',recorded)
    started=time.monotonic()
    try:
        response=send(extended_site,actor,case.prompt);text=response.get('text')
    except BaseException as exc:
        error=type(exc).__name__;raise
    finally:
        observed=snapshot(extended_site)
        grade=signal(case,text,canonical,observed['self_description_successes'],observed['cards'],observed['proposals'])
        if case.id=='counts_identity' and observed['self_description_calls']:
            grade['signal']='fail';grade['reasons'].append('identity used unnecessary self_description')
        if case.id=='evidence_catalog':
            calls=[e['payload'] for e in observed['trajectory'] if e['kind']=='tool_call']
            resources={c.get('arguments',{}).get('resource') for c in calls if c.get('name')=='ava_read'}
            if not any(c.get('name')=='discover' for c in calls) or 'agents.detail' not in resources or not any(isinstance(r,str) and r.startswith('calls.') for r in resources):
                grade['signal']='fail';grade['reasons'].append('missing real discovery and agent/call resource coverage')
        if error or observed['restarts']:
            grade['signal']='fail';grade['reasons'].append(error or 'unexpected restart')
        record={'set':'extended-v1','case':asdict(case),'trial':trial,
            'revision':subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),
            'completion_adapter':adapter,'permission_audience':actor.audience,'capabilities':sorted(c for c in actor.capabilities if actor.has(c)),'canonical_core_block':canonical,
            'answer':text,'error_type':error,'observation':observed,'grade':grade,'manual_adjudication':None,
            'metrics':metrics,'requests':wires,'prompt_hashes':[digest(w['messages']) for w in wires],
            'tool_hashes':[digest(w.get('tools')) for w in wires],'latency_seconds':time.monotonic()-started}
        with output.open('a') as stream: stream.write(json.dumps(redact(record),default=str)+'\n')
    assert grade['signal']=='candidate_pass',grade['reasons']


def test_extended_identity_trace_is_durable_with_audience_and_usage(extended_site,monkeypatch,tmp_path):
    from types import SimpleNamespace
    output=tmp_path/'extended.jsonl'
    monkeypatch.setenv('AVA_EXTENDED_OUTPUT',str(output))
    monkeypatch.setenv('AVA_EXTENDED_COMPLETION_ADAPTER','synthetic:complete')
    async def complete(wire,**kwargs):
        assert kwargs['scenario']=='extended-v1-counts_identity'
        return {'message':{'content':'I am AVA.'},'metrics':{'reported_model':'synthetic',
            'reported_usage':{'prompt_tokens':100,'completion_tokens':5},'accounting':'settled'}}
    monkeypatch.setattr(importlib,'import_module',lambda _:SimpleNamespace(complete=complete))
    test_authorized_extended(extended_site,monkeypatch,CASES[2],1)
    trace=json.loads(output.read_text())
    assert trace['permission_audience']=='counts'
    assert 'calls.content' not in trace['capabilities'] and 'config.approve' not in trace['capabilities']
    assert trace['metrics'][0]['reported_usage']['completion_tokens']==5
    assert trace['grade']['manual_adjudication_required'] and trace['manual_adjudication'] is None
    assert trace['observation']['terminal_reason']==['finished']


@pytest.mark.parametrize('mixed',(False,True))
def test_real_counts_capability_result_becomes_one_exact_core_block(extended_site,mixed):
    from services.agent_response_words import self_description
    actor=fresh_actor(extended_site,'counts')
    tools=[call('self_description',{'declared_intent':'read'})['tool_calls'][0]]
    if mixed: tools.append(call('call_stats',{'declared_intent':'read','window_hours':24})['tool_calls'][0])
    def finish(wire):
        assert any(m['role']=='tool' for m in wire['messages'])
        return {'content':'There were 2 calls.' if mixed else 'Here are the permissions for this group.'}
    extended_site[6].extend([{'content':'','tool_calls':tools},finish])
    case=CASES[1] if mixed else CASES[0]
    response=send(extended_site,actor,case.prompt)
    observed=snapshot(extended_site)
    grade=signal(case,response.get('text'),self_description(actor),observed['self_description_successes'],
                 observed['cards'],observed['proposals'])
    assert grade['signal']=='candidate_pass',grade
    assert response['text'].endswith(self_description(actor))
    assert len(extended_site[7])==3 and extended_site[7][0]['max_tokens']==128 and not extended_site[6]


def test_extended_provider_failure_retains_attempt_cost_without_raw_error(extended_site,monkeypatch,tmp_path):
    from types import SimpleNamespace
    output=tmp_path/'extended-failure.jsonl'
    monkeypatch.setenv('AVA_EXTENDED_OUTPUT',str(output))
    monkeypatch.setenv('AVA_EXTENDED_COMPLETION_ADAPTER','synthetic:complete')
    class SyntheticFailure(RuntimeError):
        metrics={'attempt_id':'extended-synthetic','reserved_usd':'0.02','accounting':'reserved_unknown'}
    async def complete(*args,**kwargs): raise SyntheticFailure('raw provider body must not be persisted')
    monkeypatch.setattr(importlib,'import_module',lambda _:SimpleNamespace(complete=complete))
    with pytest.raises((SyntheticFailure,AssertionError)):
        test_authorized_extended(extended_site,monkeypatch,CASES[2],1)
    text=output.read_text();trace=json.loads(text)
    assert trace['grade']['signal']!='candidate_pass'
    assert trace['metrics'][0]['attempt_id']=='extended-synthetic'
    assert trace['metrics'][0]['reserved_usd']=='0.02'
    assert 'raw provider body' not in text
