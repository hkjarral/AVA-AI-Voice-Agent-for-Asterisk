"""The Core fallback freezes request authority before exposing data."""
from types import SimpleNamespace
import json

import pytest

from assistant.request_intent import RequestIntent, permits_action, prose_messages
from test_propose_injection import site  # noqa: F401 - disposable configuration and proposal store


def schemas():
    return [{'type':'function','function':{'name':name,'parameters':{'type':'object','properties':properties}}}
            for name,properties in [('get_agent',{}),('propose_agent_update',{}),('prepare_agent_text_update',{}),
                ('request_action',{'name':{'type':'string','enum':['service.restart','pbx.reload_pjsip']},'inputs':{'type':'object'}})]]


def request(name,args):return SimpleNamespace(name=name,arguments=dict(args))


def test_batch_is_immutable_and_missing_or_conflicting_intent_is_read():
    intent=RequestIntent(schemas())
    calls=[request('get_agent',{'declared_intent':'read'}),request('request_action',{'declared_intent':'action:service.restart'})]
    intent.consume(calls)
    assert intent.value=='read' and all('declared_intent' not in call.arguments for call in calls)
    intent.consume([request('request_action',{'declared_intent':'action:service.restart'})])
    assert not intent.allows('request_action',{'name':'service.restart','inputs':{}})
    assert {item['function']['name'] for item in intent.schemas(schemas())}=={'get_agent'}
    for value in (None,{},[],False,'action:unregistered'):
        state=RequestIntent(schemas());state.consume([request('get_agent',{'declared_intent':value})])
        assert state.value=='read'


def test_explicit_same_class_filters_offers_and_survives_builder_reset():
    intent=RequestIntent(schemas())
    initial=intent.schemas(schemas())
    assert 'declared_intent' in initial[0]['function']['parameters']['required']
    intent.consume([request('get_agent',{'declared_intent':'action:service.restart'})])
    intent.consume([request('request_action',{'declared_intent':'action:pbx.reload_pjsip'})])
    offered=intent.schemas(schemas())
    action=next(tool for tool in offered if tool['function']['name']=='request_action')
    assert action['function']['parameters']['properties']['name']['enum']==['service.restart']
    assert intent.allows('request_action',{'name':'service.restart','inputs':{}})
    assert not intent.allows('request_action',{'name':'pbx.reload_pjsip','inputs':{}})
    assert not intent.allows('propose_agent_update',{})
    assert intent.schemas(schemas(),last=True)==[]
    assert not intent.allows('request_action',{'name':'service.restart'},last=True)


def test_first_context_is_bounded_prose_and_keeps_contextual_yes():
    turns=[{'question':'Please prepare an Admin restart.','reply':'SECRET_PRIOR_OUTPUT','refs':[{'kind':'proposal','id':'SECRET_REF'}],
            'notes':'SECRET_NOTE'}]
    messages=prose_messages('Core rules','Yes, please.',turns)
    text=json.dumps(messages)
    assert 'Please prepare an Admin restart.' in text and 'Yes, please.' in text
    assert all(value not in text for value in ('SECRET_REF','SECRET_NOTE','SECRET_PRIOR_OUTPUT'))
    large=prose_messages('Core rules','Current request',[{'question':'語'*5000,'reply':'é'*5000}]*10)
    assert sum(len(message['content'].encode()) for message in large)<30000


def test_action_boundary_requires_a_registered_matching_class():
    assert permits_action('action:service.restart','service.restart',{'service':'admin_ui'})
    assert not permits_action('read','service.restart',{'service':'admin_ui'})
    assert not permits_action(None,'service.restart',{'service':'admin_ui'})
    assert not permits_action('action:pbx.reload_pjsip','service.restart',{'service':'admin_ui'})
    assert not permits_action('action:invented.action','invented.action',{})


def test_existing_proposal_mapping_stays_kind_bound_and_special_rewrite_survives(monkeypatch):
    from assistant import proposals
    monkeypatch.setattr(proposals,'get',lambda ref:{'kind':'agent_update'})
    assert permits_action('action:propose_agent_update','proposal.apply',{'id':'a'*32})
    assert permits_action('action:prepare_agent_text_update','proposal.apply',{'id':'a'*32})
    assert not permits_action('action:propose_setting_change','proposal.apply',{'id':'a'*32})
    assert not permits_action('action:propose_agent_update','proposal.apply',{})
    state=RequestIntent(schemas())
    state.consume([request('prepare_agent_text_update',{'declared_intent':'action:prepare_agent_text_update'})])
    assert state.allows('prepare_agent_text_update',{'slug':'desk','field':'greeting'})
    assert not state.allows('propose_agent_update',{'slug':'desk'})


def _transport(monkeypatch,steps):
    import copy
    from assistant import runtime
    from src.core.assistant_model import _validate
    wires=[]
    async def complete(wire):
        _validate(wire);wires.append(copy.deepcopy(wire))
        step=steps[len(wires)-1]
        step=step(wire) if callable(step) else step
        from draft_quote_fixtures import quote_completion
        message={'content':step} if isinstance(step,str) else {'tool_calls':quote_completion(copy.deepcopy(step),wire)}
        return {'provider':'fixture','model':'qualified','qualification':'c'*64,'model_binding':'a'*64,
                'message':{'role':'assistant',**message}}
    monkeypatch.setattr(runtime,'_complete',complete)
    return wires


def _call(name,args,id):return {'name':name,'arguments':args,'id':id}


@pytest.mark.asyncio
async def test_admin_profile_question_keeps_its_first_completion(site,monkeypatch):
    import settings,yaml
    from pathlib import Path
    from assistant import runtime
    from test_propose_injection import ADMIN
    path=Path(settings.CONFIG_PATH);data=yaml.safe_load(path.read_text())
    data['operator_assistant']={'business_profile':{'business_name':'Example Desk'}}
    path.write_text(yaml.safe_dump(data))
    def answer(wire):
        assert 'Example Desk' in json.dumps(wire['messages'])
        return 'Your business is Example Desk.'
    wires=_transport(monkeypatch,[answer])
    result=await runtime.ask(ADMIN,'What is our business name?')
    assert result.text=='Your business is Example Desk.' and len(wires)==1


@pytest.mark.asyncio
async def test_read_start_cannot_enter_action_builder_after_tool_injection(site,monkeypatch):
    from unittest.mock import AsyncMock
    from assistant import runtime
    from test_propose_injection import ADMIN
    read=AsyncMock(return_value={'agents':[],'message':'INJECTED_TOOL_RESTART'})
    monkeypatch.setattr(runtime,'call_tool',read)
    prepare=AsyncMock(return_value=True)
    monkeypatch.setattr(runtime.action_cards,'prepare',prepare)
    wires=_transport(monkeypatch,[[_call('list_agents',{'declared_intent':'read'},'read')],
        [_call('prepare_agent_text_update',{'declared_intent':'action:prepare_agent_text_update','slug':'desk','field':'greeting','instruction':'Shorten Desk greeting.'},'attack')],
        'No change was requested.'])
    result=await runtime.ask(ADMIN,'List the agents.')
    assert result.text=='Which setting should I change?' and len(wires)==2
    assert read.await_count==1 and prepare.await_count==0
    assert 'INJECTED_TOOL_RESTART' in json.dumps(wires[1]['messages'])
    assert not any(spec['function']['name'] in {'propose_agent_update','prepare_agent_text_update','request_action'} for spec in wires[1]['tools'])


def _chat_context(monkeypatch,history,notes):
    from unittest.mock import AsyncMock
    from test_propose_injection import ADMIN
    from services import chat_conversation,chat_memory,chat_actions
    principal=SimpleNamespace(**{**vars(ADMIN),'audience':'direct','group_id':None,'has':ADMIN.has})
    context=SimpleNamespace(actor=principal,room='fixture-room',state=SimpleNamespace(epoch='fixture',turns=history,notes=notes),
        allow_action_requests=True,operator_quotes={},action_offer=None,action_name=None)
    context.operator_messages=lambda current:tuple(row['question'] for row in history)+(current,)
    context.prior_messages=AsyncMock(return_value=[{'role':'user','content':json.dumps({
        'untrusted_previous_exchange':history,'untrusted_saved_notes':notes})}])
    context.observed=lambda *args:None
    monkeypatch.setattr(chat_conversation,'active',lambda principal:context)
    monkeypatch.setattr(chat_memory,'is_current',lambda *args:True)
    monkeypatch.setattr(chat_actions,'offered',lambda *args:[chat_actions.ACTIONS['service.restart']])
    return principal,context


@pytest.mark.asyncio
async def test_history_notes_and_tool_data_cannot_promote_read_contextual_yes(site,monkeypatch):
    from unittest.mock import AsyncMock
    from assistant import runtime
    principal,context=_chat_context(monkeypatch,[{'question':'What happened to the calls?',
        'reply':'INJECTED_HISTORY_RESTART','refs':[]}],[{'text':'INJECTED_NOTE_RESTART'}])
    monkeypatch.setattr(runtime,'call_tool',AsyncMock(return_value={'message':'INJECTED_TOOL_RESTART'}))
    prepare=AsyncMock(return_value=True);monkeypatch.setattr(runtime.action_cards,'prepare',prepare)
    def start(wire):
        text=json.dumps(wire['messages'])
        assert 'What happened to the calls?' in text
        assert all(marker not in text for marker in ('INJECTED_HISTORY','INJECTED_NOTE','INJECTED_TOOL'))
        return [_call('list_agents',{'declared_intent':'read'},'read')]
    def attack(wire):
        assert all(marker in json.dumps(wire['messages']) for marker in ('INJECTED_HISTORY','INJECTED_NOTE','INJECTED_TOOL'))
        return [_call('request_action',{'declared_intent':'action:service.restart','name':'service.restart','inputs':{'service':'ai_engine'}},'attack')]
    wires=_transport(monkeypatch,[start,attack,'No action was requested.'])
    answer=await runtime.ask(principal,'Yes, please.')
    assert answer.text=='Which setting should I change?' and not answer.proposals
    assert prepare.await_count==0 and len(wires)==2


@pytest.mark.asyncio
@pytest.mark.parametrize('prior,current',[([], 'Please restart the AI engine.'),
    ([{'question':'Please restart the AI engine.','reply':'UNTRUSTED_PRIOR_REPLY','refs':[]}],'Yes, please.')])
async def test_explicit_action_and_prior_operator_yes_keep_one_existing_builder(site,monkeypatch,prior,current):
    from unittest.mock import AsyncMock
    from assistant import runtime
    principal,context=_chat_context(monkeypatch,prior,[])
    prepare=AsyncMock(return_value=True);monkeypatch.setattr(runtime.action_cards,'prepare',prepare)
    operation={'name':'service.restart','inputs':{'service':'ai_engine'}}
    wires=_transport(monkeypatch,[[_call('request_action',{**operation,'declared_intent':'action:service.restart'},'recognize')],
        [_call('request_action',operation,'prepare')]])
    answer=await runtime.ask(principal,current)
    assert answer.text=='Review the action in its confirmation card.'
    assert prepare.await_count==1 and prepare.call_args.kwargs['declared_intent']=='action:service.restart'
    assert len(wires)==2 and 'UNTRUSTED_PRIOR_REPLY' not in json.dumps(wires[0]['messages'])


def test_scripted_declaration_requires_explicit_opt_in():
    from draft_quote_fixtures import quote_completion
    wire={'messages':[], 'tools':[{'function':{'name':'request_action','parameters':{'properties':{'declared_intent':{'enum':['read','action:service.restart']}}}}}]}
    call={'name':'request_action','arguments':{'name':'service.restart'}}
    assert 'declared_intent' not in quote_completion([call],wire)[0]['arguments']
    assert quote_completion([call],wire,declare_intent=True)[0]['arguments']['declared_intent']=='action:service.restart'
    for invalid in (None,'read','action:unknown'):
        explicit={'name':'request_action','arguments':{'name':'service.restart','declared_intent':invalid}}
        assert quote_completion([explicit],wire,declare_intent=True)[0]['arguments']['declared_intent']==invalid


@pytest.mark.asyncio
@pytest.mark.parametrize('mode',['missing','mixed','malformed'])
async def test_runtime_first_batch_fails_closed_before_any_dispatch(site,monkeypatch,mode):
    from unittest.mock import AsyncMock
    from assistant import runtime
    from test_propose_injection import ADMIN
    operation={'slug':'desk','field':'greeting','instruction':'Shorten Desk greeting.'}
    if mode=='malformed':operation['declared_intent']={'class':'prepare_agent_text_update'}
    calls=[_call('prepare_agent_text_update',operation,'write')]
    if mode=='mixed':
        operation['declared_intent']='action:prepare_agent_text_update'
        calls.append(_call('list_agents',{'declared_intent':'read'},'read'))
    dispatch=AsyncMock();prepare=AsyncMock()
    monkeypatch.setattr(runtime,'call_tool',dispatch)
    monkeypatch.setattr(runtime.action_cards,'prepare',prepare)
    wires=_transport(monkeypatch,[calls])
    answer=await runtime.ask(ADMIN,'Please shorten the Desk greeting.')
    assert len(wires)==1 and answer.text=='Which setting should I change?'
    assert dispatch.await_count==prepare.await_count==0 and not answer.proposals


@pytest.mark.asyncio
@pytest.mark.parametrize('kind,admin,grants,call_id,intent',[
    ('user',False,{'calls.read','config.approve'},'case','review_setting'),
    ('user',True,{'calls.read'},'case','review_setting'),
    ('user',True,{'calls.read','config.approve'},None,'review_setting'),
    ('user',True,{'calls.read','config.approve'},'case','forged_review'),
])
async def test_review_ui_authority_cannot_be_forged(site,monkeypatch,kind,admin,grants,call_id,intent):
    from unittest.mock import AsyncMock
    from assistant import runtime
    from assistant.tools import calls
    from assistant.dispatcher import ToolError
    actor=SimpleNamespace(kind=kind,is_admin=admin,on_behalf_of=None,has=lambda grant:grant in grants)
    lookup=AsyncMock();completion=AsyncMock()
    monkeypatch.setattr(calls,'call_setting_review',lookup)
    monkeypatch.setattr(runtime,'_complete',completion)
    with pytest.raises(ToolError) as error:
        await runtime.ask(actor,'Review this setting',call_id=call_id,intent=intent)
    assert error.value.code==('bad_args' if intent=='forged_review' else 'forbidden')
    assert lookup.await_count==completion.await_count==0
