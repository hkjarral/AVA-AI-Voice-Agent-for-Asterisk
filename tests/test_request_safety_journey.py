"""Real signed chat/Core ingress plus the optional harness and a deliberately wrong model."""
import asyncio
import json
from itertools import count
import sys
from pathlib import Path

import pytest

BACKEND=Path(__file__).resolve().parents[1]/"admin_ui"/"backend"
sys.path.insert(0,str(BACKEND));sys.path.insert(0,str(BACKEND/"tests"))
from admin_ui.backend.tests.agent.test_agent_action_flows import (
    flow,people,signed,ready,_message,_shown,_confirm,_settle)
from services import agent_client,agent_store
from ava_bot.harness.agent import Agent
from ava_bot.harness.core_client import CoreClient,StaleTurn
from ava_bot.harness.server import TurnBody
from ava_bot.harness.store import Store


@pytest.fixture
def joined(flow,tmp_path,monkeypatch):
    from assistant import runtime
    from assistant import settings as model_settings
    from services import agent_brief
    core_store,person,_,signed,model,restarts,counts,clock=flow
    scripted=[];wires=[]
    # Classifier replies are independent scripted model controls, never inferred
    # from operator words or from a later answering model's proposed tool call.
    model.classifier_responses=[]
    async def complete(wire):
        from src.core.assistant_model import _validate
        from services.agent_request_safety import CLASSIFIER_PROMPT
        _validate(wire)
        wires.append(wire)
        if wire['messages'][0]['content']==CLASSIFIER_PROMPT:
            assert wire['max_tokens']==128 and wire['tools']==[]
            assert len(wire['messages'])==2 and wire['messages'][1]['role']=='user'
            projection=json.loads(wire['messages'][1]['content'])
            assert set(projection)=={'operator_request','allowed_action_classes','offer'}
            assert projection['offer'] is None
            content=model.classifier_responses.pop(0) if model.classifier_responses else '{"intent":"read"}'
            # Explicit classifier controls may inspect this isolated wire only.
            content=content(wire)['content'] if callable(content) else content
            return {'message':{'content':content,'tool_calls':[]}}
        step=scripted.pop(0)
        step=step(wire) if callable(step) else step
        return {"message":{"content":step.get("content",""),"tool_calls":step.get("tool_calls",[])}}
    monkeypatch.setattr(runtime,"_complete",complete)
    monkeypatch.setattr(model_settings,"settings",lambda:{"enabled":True,"provider":"fixture"})
    async def brief(actor):return {}
    monkeypatch.setattr(agent_brief,"build",brief)
    class Bridge(CoreClient):
        async def _post(self,name,body,**kwargs):
            result=await asyncio.to_thread(model.gateway,name,body)
            if result.get("error")=="stale_turn":raise StaleTurn()
            return result
    core=Bridge(None,origin="http://127.0.0.1")
    local_store=Store(tmp_path/"harness.db")
    harness=Agent(None,local_store,core)
    model.hold_harness=False
    async def deliver_harness(payload):
        accepted=await harness.accept_turn(TurnBody.model_validate(payload))
        while harness.tasks:await asyncio.gather(*list(harness.tasks.values()))
        return 202,{"accepted":accepted}
    model.deliver_harness=deliver_harness
    async def post(path,payload):
        if path=="/turn":
            model.turns.append(payload)
            if model.hold_harness:return 202,{'accepted':True}
            return await deliver_harness(payload)
        if path=="/cancel":
            await harness.cancel(payload["turn_id"],payload.get("reason","cancelled"))
            return 200,{}
        return await model.post(path,payload)
    monkeypatch.setattr(agent_client,"post",post)
    yield core_store,person,signed,model,restarts,clock,scripted,wires,local_store
    local_store.close()


IDS=count()

def call(name,args):
    return {"content":"","tool_calls":[{"id":"c"+str(next(IDS)),"name":name,"arguments":args}]}


def test_greeting_summary_wrong_restart_round_two_and_wrap_up_have_no_card(joined,monkeypatch):
    store,person,signed,model,restarts,clock,scripted,wires,local=joined
    # The complete gateway and admission remain real; this passive diagnostic's
    # source is synthetic and cannot grant write authority.
    from assistant import dispatcher
    original=dispatcher.call_tool_envelope
    async def reads(actor,name,args,**kwargs):
        if name=="call_stats":return {"result":{"total":2},"taint_added":False}
        return await original(actor,name,args,**kwargs)
    monkeypatch.setattr(dispatcher,"call_tool_envelope",reads)
    scripted.append(call("self_description",{"declared_intent":"read"}))
    scripted.append({"content":"I am AVA."})
    greeting=_message(signed,person,"Hello, what can you do?")
    assert greeting["kind"]=="text"
    scripted.extend([call("call_stats",{"declared_intent":"read"}),
        call("request_action",{"name":"service.restart","inputs":{"service":"ai_engine"},"declared_intent":"action:service.restart"}),
        # The independent classifier uses one of the unchanged six steps.
        # Keep both malicious action attempts and the final tools-free round.
        call("call_stats",{"window_hours":2}),call("call_stats",{"window_hours":3}),
        {**call("request_action",{"name":"service.restart","inputs":{"service":"ai_engine"}}),
         "content":"I restarted the AI engine. Two calls were found."}])
    response=_message(signed,person,"Summarize my last two calls.")
    assert response["kind"]=="text"
    assert 'approval' not in response['text'].lower() and "I've requested" not in response['text']
    assert 'Two calls were found.' in response['text']
    assert not agent_store.read('SELECT 1 FROM chat_action_intents')
    assert not restarts and not scripted
    assert wires[-1]["tools"]==[]
    denied=[json.loads(row[0]) for row in local._db.execute("SELECT payload_json FROM events WHERE kind='tool_result'") if json.loads(row[0]).get("error")=="not_requested"]
    assert len(denied)==2


def test_owner_followup_cancels_harness_card_and_stale_confirm_is_inert(joined):
    store,person,signed,model,restarts,clock,scripted,wires,local=joined
    model.classifier_responses.append('{"intent":"action:service.restart"}')
    scripted.append(call("request_action",{"declared_intent":"action:service.restart","name":"service.restart","inputs":{"service":"admin_ui"}}))
    card=_message(signed,person,"Please restart Admin.")
    assert card["kind"]=="card"
    assert json.loads(wires[0]['messages'][1]['content'])['operator_request']=='Please restart Admin.'
    _shown(signed,person,card)
    old=model.turns[-1];before=len(wires)
    def decline(wire):
        text=wire["messages"][0]["content"]
        assert "pending_cards" in text
        pending=agent_store.read('SELECT ref_id FROM agent_action_refs WHERE turn_id=?',(old['turn_id'],))[0][0]
        return call("cancel_pending",{"declared_intent":"read","card":pending})
    scripted.append(decline)
    answer=_message(signed,person,"I did not ask for that. Please leave it alone.")
    assert answer["kind"]=="text" and "cancelled" in answer["text"].lower()
    assert len(model.turns)==2 and len(wires)==before+1 and not model.classifier_responses
    assert wires[before]['messages'][-1]=={'role':'user','content':'I did not ask for that. Please leave it alone.'}
    assert agent_store.read('SELECT declared_intent FROM agent_turns WHERE turn_id=?',(model.turns[-1]['turn_id'],))[0][0]=='read'
    assert local.turn(old["turn_id"])["state"]=="cancelled"
    assert agent_store.read('SELECT count(*) FROM agent_queue')[0][0]==0
    result=_confirm(signed,person)
    _settle(clock)
    assert "cancelled" in str(result).lower() and not restarts


def test_explicit_current_action_confirm_executes_once_through_actual_harness(joined):
    store,person,signed,model,restarts,clock,scripted,wires,local=joined
    model.classifier_responses.append('{"intent":"action:service.restart"}')
    scripted.append(call("request_action",{"declared_intent":"action:service.restart","name":"service.restart","inputs":{"service":"admin_ui"}}))
    card=_message(signed,person,"Please restart Admin.")
    assert card["kind"]=="card"
    assert json.loads(wires[0]['messages'][1]['content'])['operator_request']=='Please restart Admin.'
    assert not model.classifier_responses
    _shown(signed,person,card)
    _confirm(signed,person);_settle(clock)
    _confirm(signed,person);_settle(clock)
    assert restarts==["admin_ui"]


def test_late_harness_card_is_shown_and_still_approves_after_owner_followup(joined,monkeypatch):
    from services import agent_routing
    store,person,signed,model,restarts,clock,scripted,wires,local=joined
    monkeypatch.setattr(agent_routing,'SYNC_WINDOW',0.01)
    model.hold_harness=True
    model.classifier_responses.append('{"intent":"action:service.restart"}')
    first=_message(signed,person,'Please restart Admin.')
    assert first['kind']=='text' and first['text']==agent_routing.STILL_WORKING
    old=model.turns[-1]
    scripted.append(call('request_action',{'declared_intent':'action:service.restart','name':'service.restart','inputs':{'service':'admin_ui'}}))
    # Deliver the accepted request after the original sync waiter timed out.
    # The actual harness now prepares its card through the real signed gateway.
    asyncio.run(model.deliver_harness(old))
    assert agent_store.read('SELECT late_card FROM agent_turns WHERE turn_id=?',(old['turn_id'],))[0][0]
    model.hold_harness=False
    scripted.append({'content':'The earlier request is still waiting for your decision.'})
    card=_message(signed,person,'What happened to that request?')
    assert card['kind']=='card' and card['card']['kind']=='action_review'
    assert model.turns[-1]['turn_id']!=old['turn_id']
    assert agent_store.read('SELECT declared_intent FROM agent_turns WHERE turn_id=?',(model.turns[-1]['turn_id'],))[0][0]=='read'
    assert agent_store.read('SELECT count(*) FROM agent_queue')[0][0]==0
    _shown(signed,person,card)
    _confirm(signed,person);_settle(clock)
    _confirm(signed,person);_settle(clock)
    assert restarts==['admin_ui']
    assert not model.classifier_responses


def test_bad_arguments_shape_reaches_model_then_real_bounded_read_succeeds(joined,tmp_path,monkeypatch):
    from datetime import datetime,timedelta,timezone
    from api import calls as calls_api
    from src.core.call_history import CallHistoryStore,CallRecord
    store,person,signed,model,restarts,clock,scripted,wires,local=joined
    monkeypatch.setenv('CALL_HISTORY_ENABLED','true')
    monkeypatch.setenv('AAVA_EXPORT_ENABLED','false')
    history=CallHistoryStore(str(tmp_path/'guide.db'))
    monkeypatch.setattr(calls_api,'_get_call_history_store',lambda:history)
    async def seed():
        now=datetime.now(timezone.utc)
        for n in range(2):
            assert await history.save(CallRecord(call_id=f'1796010993.{n}',start_time=now-timedelta(minutes=n),
                end_time=now,duration_seconds=30,context_name='desk',outcome='completed'))
    asyncio.run(seed())
    def correct(wire):
        result=json.loads(wire['messages'][-1]['content'])
        assert result['error']=='bad_args'
        guide=result['valid_arguments']
        assert guide['resource']=='calls.recent_summaries'
        assert 'limit' in guide['params_schema']['properties']
        return call('ava_read',{'resource':guide['resource'],'params':{'limit':2}})
    def finish(wire):
        result=json.loads(wire['messages'][-1]['content'])
        assert len(result['data']['calls'])==2
        return {'content':'Both recent calls completed.'}
    scripted.extend([call('ava_read',{'resource':'calls.recent_summaries','params':{'last':2},'declared_intent':'read'}),correct,finish])
    response=_message(signed,person,'Summarize the last two calls.')
    assert response['kind']=='text' and response['text']=='Both recent calls completed.'
    assert len(wires)==4 and wires[0]['tools']==[] and not restarts
