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


def test_signed_fast_numeric_request_does_not_need_a_model(call_card,signed,monkeypatch):
    from services import chat_actions
    _,owner,_,job,events,_,proof=call_card
    requests=[]
    monkeypatch.setattr(chat_actions,"request",lambda person,room,name,inputs,**kw: (requests.append((name,inputs)) or {"kind":"text","text":"Prepared fixture review."},None))
    result=signed("/internal/chat/message",{**wire(owner),"text":"call 2765 and say Hello there","want_receipt":True}).json()
    assert "Prepared fixture" in str(result) and requests==[("call.place",{"number":"2765","message":"Hello there"})]
    assert not events


@pytest.mark.parametrize("count",[0,1,2])
def test_named_request_uses_only_scoped_find_contact_and_selected_choice(call_card,signed,monkeypatch,count):
    from services import chat_actions,contact_candidates
    from assistant import dispatcher
    _,owner,_,job,events,_,proof=call_card
    looked=[];requests=[]
    async def find(person,name,args):
        assert name=="find_contact" and args=={"name":"Example Person"}
        lookup=contact_candidates.for_principal(person)
        assert lookup and lookup.accepts(args["name"])
        looked.append(name)
        return lookup.publish([(f"Example Person {i}",f"1555123456{i}","2026-11-24","call_history") for i in range(count)],args["name"],10,count=count)
    monkeypatch.setattr(dispatcher,"call_tool",find)
    monkeypatch.setattr(chat_actions,"request",lambda person,room,name,inputs,**kw: (requests.append(inputs) or {"kind":"text","text":"Prepared named fixture review."},None))
    result=signed("/internal/chat/message",{**wire(owner),"text":"call Example Person and say Hello there","want_receipt":True}).json()
    assert looked==["find_contact"]
    if count==0:
        assert "number" in str(result).lower() and not requests
    elif count==1:
        assert requests[0]["number"]=="15551234560" and requests[0]["recipient"]=="Example Person 0"
    else:
        assert result["card"]["kind"]=="contact_candidates" and not requests
        handle=result["card"]["buttons"][1]["item_id"]
        selected=signed("/internal/chat/message",{**wire(owner),"text":"pick "+handle,"want_receipt":True}).json()
        assert requests[0]["number"]=="15551234561" and "Prepared named" in str(selected)


def test_explicit_named_number_takes_precedence_over_contact_lookup(call_card,signed,monkeypatch):
    from services import chat_actions
    from assistant import dispatcher
    _,owner,_,_,_,_,_=call_card
    requests=[]
    async def forbidden(*args,**kwargs):
        raise AssertionError("explicit phone number must not search contacts")
    monkeypatch.setattr(dispatcher,"call_tool",forbidden)
    monkeypatch.setattr(chat_actions,"request",lambda person,room,name,inputs,**kw:(requests.append(inputs) or {"kind":"text","text":"Prepared explicit destination."},None))
    response=signed("/internal/chat/message",{**wire(owner),"text":"Call Alex at 15555550123 and say The synthetic package arrived.","want_receipt":True}).json()
    assert "Prepared explicit" in str(response)
    assert requests==[{"number":"15555550123","recipient":"Alex","message":"The synthetic package arrived."}]


def test_call_request_never_enters_activity_text_even_when_capture_enabled(call_card,signed,monkeypatch):
    from services import chat_actions
    store,owner,_,_,_,_,_=call_card
    with store.transaction() as db:
        db.execute("INSERT OR REPLACE INTO assistant_activity_settings VALUES(1,1)")
    monkeypatch.setattr(chat_actions,"request",lambda *args,**kwargs:({"kind":"text","text":"Prepared fixture review."},None))
    signed("/internal/chat/message",{**wire(owner),"text":"call 2765 and say CALL_CONTENT_CANARY","want_receipt":True})
    with store.transaction() as db:
        rows=db.execute("SELECT * FROM assistant_actions WHERE kind='message'").fetchall()
        assert rows and "2765" not in str([tuple(row) for row in rows]) and "CALL_CONTENT_CANARY" not in str([tuple(row) for row in rows])
