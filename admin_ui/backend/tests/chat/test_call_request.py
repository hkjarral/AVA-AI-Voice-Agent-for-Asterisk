"""The deterministic pilot path builds a card and resolves names only through find_contact."""
import pytest
from .test_call_native_controls import call_card
from .test_apply import people,signed,wire


@pytest.mark.parametrize("text,number,message",[
    ("please call 2765 and tell them the update is complete","2765","the update is complete"),
    ("Can you dial +1 (202) 555-0141 and say: Ready now","12025550141","Ready now"),
    ("ring 2765 with this message: Ready &amp; waiting","2765","Ready & waiting"),
    ("call <tel:2765|2765> and notify them that Ready","2765","Ready"),
])
def test_ported_pilot_grammar(text,number,message):
    from services.chat_call_request import parse_request
    assert parse_request(text)=={"number":number,"message":message}


def test_grammar_does_not_infer_missing_destination_or_message():
    from services.chat_call_request import parse_request
    assert parse_request("How many calls today?") is None
    assert parse_request("call 2765") is None
    with pytest.raises(ValueError):
        parse_request("call <tel:2765|9999> and say Hello")


@pytest.mark.parametrize("text", ["call 2765 and say Hello there", "Call Example Person and say Ready", "Call Alex at 15555550123 and say Ready"])
def test_native_prose_uses_conversation_and_never_pilot_parser(call_card,signed,monkeypatch,text):
    from services import chat_call_request
    from api import chat_gateway
    from assistant.runtime import Answer
    _,owner,_,_,events,_,_=call_card
    def forbidden(*args,**kwargs):
        raise AssertionError("The retired pilot grammar must not handle conversational prose")
    monkeypatch.setattr(chat_call_request,"fast_request",forbidden)
    seen=[]
    async def ask(person,question,**kwargs):
        from services.chat_conversation import active
        seen.append((question,active(person)))
        return Answer(text="Which greeting should I use?")
    monkeypatch.setattr(chat_gateway,"ask",ask)
    result=signed("/internal/chat/message",{**wire(owner),"text":text,"want_receipt":True}).json()
    # First-use handling may request the same text again; it must still never use pilot grammar.
    if not seen:
        from .test_apply import acknowledge
        acknowledge(signed,wire(owner),result)
        result=signed("/internal/chat/message",{**wire(owner),"text":text,"want_receipt":True}).json()
    assert seen and seen[-1][0]==text and seen[-1][1] is not None
    assert "Which greeting" in str(result) and not events


def test_legacy_shared_runtime_collects_fragment_from_confirmed_operator_history(call_card,signed,monkeypatch):
    from api import chat_gateway
    from assistant.runtime import Answer,ModelInfo
    from services import chat_actions
    from .test_actions_model import model
    from .test_apply import acknowledge
    _,owner,_,_,_,card,proof=call_card
    original_ask=chat_gateway.ask
    async def missing(person,question,**kwargs):
        return Answer(text="What number and greeting should I use?",model=ModelInfo(provider="fixture",model="local-test"))
    monkeypatch.setattr(chat_gateway,"ask",missing)
    initial={**wire(owner),"text":"Please place a call and say Ready.","want_receipt":True}
    response=signed("/internal/chat/message",initial).json()
    acknowledge(signed,wire(owner),response)
    if "stored" in response.get("text",""):
        response=signed("/internal/chat/message",initial).json()
        acknowledge(signed,wire(owner),response)
    assert "What number" in response["text"]
    monkeypatch.setattr(chat_gateway,"ask",original_ask)
    values={"number":"2765","message":"Ready.","greeting":"Hello"}
    wires=model(monkeypatch,{"name":"call.place","inputs":values})
    captured=[]
    monkeypatch.setattr(chat_actions,"request",lambda person,room,name,inputs,**kwargs:(captured.append(inputs) or card,proof))
    result=signed("/internal/chat/message",{**wire(owner),"text":"2765, greeting Hello","want_receipt":True}).json()
    assert result.get("kind")=="card",result
    assert captured==[values]
    import json
    builder=json.loads(wires[1]["messages"][1]["content"])
    assert builder["operator_messages"]==[initial["text"],"2765, greeting Hello"]


@pytest.mark.parametrize('text',['Cancel','Keep current wording'])
def test_exact_pending_edit_keep_command_is_core_scoped_before_model(call_card,signed,monkeypatch,text):
    from services import chat_call_flow
    from api import chat_gateway
    _,owner,_,job,events,_,_=call_card
    seen=[]
    def keep(person,room,native=None):
        seen.append((person.on_behalf_of.id,room,native))
        return {'kind':'text','text':'Edit cancelled. The current call card is unchanged.'},None
    async def forbidden(*args,**kwargs):
        raise AssertionError('Core handles the fixed pending-edit keep command')
    monkeypatch.setattr(chat_call_flow,'keep_edit',keep)
    monkeypatch.setattr(chat_gateway,'ask',forbidden)
    result=signed('/internal/chat/message',{**wire(owner),'text':text,'want_receipt':True}).json()
    assert seen==[(owner.on_behalf_of.id,owner.external_id,None)]
    assert 'card is unchanged' in result['text'] and not events and job['state']=='draft'
