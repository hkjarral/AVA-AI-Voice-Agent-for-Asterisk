"""Partial call conversation is scoped, ephemeral and never itself authority."""
import json
from types import SimpleNamespace
import pytest
from services import agent_request_safety as safety
from .test_agent_gateway import agent  # noqa: F401


def actor(account='a', link='l', group=None):
    return SimpleNamespace(link_id=link, on_behalf_of=SimpleNamespace(id=account), installation_binding='i',group_id=group)


@pytest.fixture(autouse=True)
def empty_cache():
    safety._CALL_WORDS.clear()
    yield
    safety._CALL_WORDS.clear()


def test_scope_epoch_restart_and_read_clear():
    person=actor()
    safety.remember_call(person,'room','e', 't1','Please place a call','action:call.place')
    assert safety.call_words(person,'room','e','+44 020 1234') == ('Please place a call','+44 020 1234')
    assert not safety.call_words(actor('b','other'),'room','e')
    assert not safety.call_words(person,'other','e')
    assert not safety.call_words(actor(group='g'),'room','e')
    assert not safety.call_words(person,'room','new-epoch')
    assert not safety.call_words(person,'room','e')
    safety.remember_call(person,'room','e','t2','Call this person','action:call.place')
    safety.remember_call(person,'room','e','t3','What calls failed today?','read')
    assert not safety.call_words(person,'room','e')
    safety.remember_call(person,'room','e','t4','Call this person','action:call.place')
    safety._CALL_WORDS.clear()  # Worker restart/cache miss never guesses old authorization.
    assert safety.call_words(person,'room','e','2765') == ('2765',)


def test_retry_cancel_expiry_and_bounds(monkeypatch):
    person=actor()
    monkeypatch.setattr(safety.time,'monotonic',lambda:100)
    safety.remember_call(person,'room','e','t1','Place a call','action:call.place')
    safety.remember_call(person,'room','e','t1','Place a call','action:call.place')
    assert safety.call_words(person,'room','e') == ('Place a call',)
    safety.clear_call(person,'room')
    assert not safety.call_words(person,'room','e')
    safety.remember_call(person,'room','e','t2','Place a call','action:call.place')
    monkeypatch.setattr(safety.time,'monotonic',lambda:401)
    assert not safety.call_words(person,'room','e')
    for index in range(20):
        safety.remember_call(person,'room','e',str(index),'x'*3000,'action:call.place')
    words=safety.call_words(person,'room','e')
    assert len(words)<=8 and sum(len(x.encode()) for x in words)<=16000


def test_classifier_context_is_operator_only_and_current_primary():
    messages=safety.classification_messages('Can you call people?', ['call.place'],call_context=('Please call someone',))
    data=json.loads(messages[1]['content'])
    assert data['operator_request']=='Can you call people?'
    assert data['unfinished_call_operator_messages']==['Please call someone']
    assert 'current question about capability' in messages[0]['content']
    assert safety.parse_classification('{"intent":"read"}', ['call.place'])=='read'


def test_signed_call_endpoint_verifies_quotes_against_operator_source(agent,monkeypatch):
    from .test_agent_gateway import env
    from services import agent_store
    from services.agent_admission import Decision
    from assistant.tools import actions
    post,turn,person,_=agent
    text='Call +002765 and explain that the work is complete'
    with agent_store.store().transaction() as db:
        db.execute('UPDATE agent_turns SET question=?,declared_intent=?,intent_status=? WHERE turn_id=?',
                   (text,'action:call.place','finished',turn.turn_id))
    requested=[]
    async def card(*args,**kwargs):
        requested.append(kwargs.get('operator_quotes'))
        return None,Decision('deny','unavailable')
    monkeypatch.setattr(actions,'request_card',card)
    inputs={'number':'+002765','message':'The work has finished.'}
    quotes={'name':text,'inputs.number':'+002765','inputs.message':'explain that the work is complete'}
    for bad in (None,{**quotes,'inputs.number':'99999'}):
        reply=post('action',env(turn,name='call.place',inputs=inputs,operator_quotes=bad)).json()
        assert reply['error']=='denied(ungrounded_call)' and not requested
    reply=post('action',env(turn,name='call.place',inputs=inputs,operator_quotes=quotes)).json()
    assert requested==[quotes] and reply['error']=='denied(unavailable)'


def test_pending_call_context_redacts_prompt_credentials_before_model(agent,monkeypatch):
    from .test_agent_gateway import env
    from services import chat_call_flow
    post,turn,person,_=agent
    pending={'job_id':'a'*32,'version':1,'content_hash':'b'*64,'field':'prompt',
             'content':{'number':'2765','greeting':'Hello','message':'Ready',
                        'prompt':'Use password=synthetic-secret-4839 to authenticate'}}
    monkeypatch.setattr(chat_call_flow,'pending_edit',lambda *args:pending)
    context=post('context',env(turn)).json()
    outbound=context['outbound_request']
    assert outbound['pending_call_edit']['content_hash']==pending['content_hash']
    assert 'synthetic-secret-4839' not in json.dumps(context)
    from assistant.runtime import _builder_messages
    builder=_builder_messages(person,('Change the prompt',),[],pending)
    assert 'synthetic-secret-4839' not in json.dumps(builder)
    assert pending['content_hash'] in json.dumps(builder)


def test_call_quote_shape_refusal_repairs_same_request_without_losing_details(agent,monkeypatch):
    from .test_agent_gateway import env
    from services import agent_store
    from services.agent_admission import Decision
    from assistant.tools import actions
    post,turn,person,_=agent
    text='Call 5550101, greet with hello from Synthetic Company and say the installation is complete'
    inputs={'number':'5550101','greeting':'Hello from Synthetic Company.','message':'The installation is complete.','verbatim':False}
    bare={'number':'5550101','greeting':'hello from Synthetic Company','message':'the installation is complete'}
    with agent_store.store().transaction() as db:
        db.execute('UPDATE agent_turns SET question=?,declared_intent=?,intent_status=? WHERE turn_id=?',
                   (text,'action:call.place','finished',turn.turn_id))
    prepared=[]
    async def card(*args,**kwargs):
        prepared.append(kwargs['operator_quotes'])
        return ({'kind':'card','card':{'kind':'action_review','fields':[['Number','5550101']], 'buttons':[]}},None),Decision('allow')
    monkeypatch.setattr(actions,'request_card',card)
    reply=post('action',env(turn,name='call.place',inputs=inputs,operator_quotes=bare)).json()
    assert reply['error']=='denied(ungrounded_call)' and not prepared
    assert reply['repair']=='retry_with_grounded_operator_quotes'
    assert all(key in reply['answer_text'] for key in ('name','inputs.number','inputs.verbatim'))
    assert text not in reply['answer_text'] and '5550101' not in reply['answer_text']
    quotes={'name':'Call','inputs.number':'5550101','inputs.greeting':bare['greeting'],
            'inputs.message':bare['message'],'inputs.verbatim':text}
    for bad in ({},{**quotes,'inputs.number':'5550199'}):
        assert post('action',env(turn,name='call.place',inputs=inputs,operator_quotes=bad)).json()['error']=='denied(ungrounded_call)'
        assert not prepared
    reply=post('action',env(turn,name='call.place',inputs=inputs,operator_quotes=quotes)).json()
    assert len(prepared)==1 and reply['card']['state']=='prepared'
    assert post('context',env(turn)).json()['turn']['declared_intent']=='action:call.place'


def test_call_tool_schema_spells_out_quotation_paths():
    from assistant.tools.actions import schema
    from services.chat_actions import ACTIONS
    params=schema([ACTIONS['call.place']])['function']['parameters']
    description=params['properties']['operator_quotes']['description']
    assert all(key in description for key in ('name','inputs.number','inputs.greeting','inputs.message','inputs.verbatim'))
    assert 'required for call.place' in description
