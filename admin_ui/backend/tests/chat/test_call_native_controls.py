"""N3 native controls reuse signed sender/card proof against an inert stored job."""
from copy import deepcopy
from hashlib import sha256
import time

import pytest

from .test_apply import people,signed,wire,delivered,acknowledge
from .installations import source
from services import chat_authority,chat_approval,chat_action_settings,chat_actions
from services.chat_call_action import BoundCall

DECIDE="/internal/chat/proposal-decision"


def _heartbeat(store,owner,now):
    from services.chat_call_flow import observe_boot_in
    with store.transaction() as db:
        observe_boot_in(db,owner.channel,owner.generation,owner.installation_binding,"0"*32,now)


@pytest.fixture
def call_card(people,monkeypatch):
    from src.core import oneshot_jobs as jobs
    store,(old,other,viewer)=people
    store.update(old.on_behalf_of.id,extra_capabilities=("outbound.call",))
    owner=chat_authority.resolve("telegram",old.external_id,**source())
    chat_action_settings.configure_action("call.place",True,expected=1,actor=owner.on_behalf_of)
    job={"job_id":"a"*32,"version":1,"content_hash":"b"*64,"binding":chat_approval._scope(owner,owner.external_id),
         "account_id":owner.on_behalf_of.id,"agent_slug":"outbound","state":"draft","created":int(time.time()),
         "expires":int(time.time())+1800,"refreshes":0,"attempt_id":None,
         "content":{"number":"15551234567","recipient":"Example","message":"Fixture message", "greeting":"Hello","prompt":"Help"}}
    events=[]
    monkeypatch.setattr(jobs,"get",lambda ident:deepcopy(job) if ident==job["job_id"] else None)
    def edit(ident,account,binding,version,digest,changes):
        assert (ident,account,binding,version,digest)==(job["job_id"],job["account_id"],job["binding"],job["version"],job["content_hash"])
        job["content"].update(changes);job["version"]+=1
        job["content_hash"]=sha256(str(job["version"]).encode()).hexdigest()
        events.append(("edit",changes));return deepcopy(job)
    def cancel(*args):
        job["state"]="cancelled";events.append(("cancel",))
    def refresh(*args):
        job["refreshes"]+=1;events.append(("refresh",));return deepcopy(job)
    monkeypatch.setattr(jobs,"edit",edit)
    monkeypatch.setattr(jobs,"cancel",cancel)
    monkeypatch.setattr(jobs,"refresh",refresh)
    _heartbeat(store,owner,int(time.time()))
    bound=BoundCall.model_validate({key:job[key] for key in BoundCall.model_fields})
    card,proof=chat_actions.card_for_bound(owner,owner.external_id,chat_actions.ACTIONS["call.place"],bound)
    delivered(store,owner,proof,"call-native")
    return store,owner,other,job,events,card,proof


def test_call_card_has_bound_approval_edit_cancel_and_refresh_controls(call_card):
    *_,card,proof=call_card
    buttons=card["card"]["buttons"]
    assert [(button["label"],button["action"]) for button in buttons] == [
        ("Approve and call","confirm"),("Edit wording","call_edit"),("Cancel","call_cancel")]
    assert all((button["item_id"],button["version"],button["hash"]) == (proof["id"],proof["version"],proof["hash"]) for button in buttons)


def test_signed_cancel_only_exact_sender_card_and_native_are_authoritative(call_card,signed):
    store,owner,other,job,events,_,proof=call_card
    command={"action":"call_cancel","native":"call-native","proof":proof}
    for identity,changes in ((wire(other),{}),(wire(owner),{"native":"other-native"}),
                             (wire(owner),{"proof":{**proof,"hash":"c"*64}})):
        assert "cancelled" not in str(signed(DECIDE,{**identity,**command,**changes}).json()).lower()
    assert not events
    response=signed(DECIDE,{**wire(owner),**command}).json()
    assert "cancelled" in str(response).lower() and job["state"]=="cancelled"
    signed(DECIDE,{**wire(owner),**command})
    assert events==[("cancel",)]
    with store.transaction() as db:
        assert db.execute("SELECT state FROM chat_action_intents WHERE id=?",(proof["id"],)).fetchone()[0]=="refused"


def test_edit_retires_original_control_then_literal_wording_updates_same_job(call_card,signed):
    store,owner,_,job,events,_,proof=call_card
    original=job["job_id"]
    response=signed(DECIDE,{**wire(owner),"action":"call_edit","native":"call-native","proof":proof}).json()
    assert "wording" in str(response).lower()
    acknowledge(signed,wire(owner),response)
    edited=signed("/internal/chat/message",{**wire(owner),"text":"The new literal fixture wording","want_receipt":True}).json()
    assert edited["card"]["kind"]=="action_review"
    assert job["job_id"]==original and job["version"]==2 and events==[("edit",{"message":"The new literal fixture wording"})]
    assert "replaced or cancelled" in str(signed(DECIDE,{**wire(owner),"action":"confirm","native":"call-native","proof":proof}).json()).lower()


def test_refresh_only_after_card_expiry_reuses_same_job_and_revokes_old_native(call_card,signed,monkeypatch):
    import services.chat_action_dispatch as dispatch
    store,owner,_,job,events,_,proof=call_card
    command={**wire(owner),"action":"call_refresh","native":"call-native","proof":proof}
    assert "expired" in str(signed(DECIDE,command).json()).lower() and not events
    now=int(time.time())+601
    monkeypatch.setattr(dispatch,"_now",lambda:now)
    monkeypatch.setattr(chat_approval,"_now",lambda:now)
    _heartbeat(store,owner,now)
    response=signed(DECIDE,command).json()
    assert response["card"]["kind"]=="action_review" and events==[("refresh",)] and job["version"]==1
    assert "unavailable" in str(signed(DECIDE,command).json()).lower()


def test_bot_boot_change_resets_only_this_installation_and_revokes_old_controls(call_card,monkeypatch):
    from src.core import oneshot_jobs as jobs
    from services.chat_call_flow import observe_boot_in
    store,owner,_,job,events,_,proof=call_card
    resets=[]
    monkeypatch.setattr(jobs,"reset_unclaimed",lambda binding:resets.append(binding),raising=False)
    with store.transaction() as db:
        observe_boot_in(db,owner.channel,owner.generation,owner.installation_binding,"0"*32,100)
        observe_boot_in(db,owner.channel,owner.generation,owner.installation_binding,"0"*32,101)
        assert not resets
        observe_boot_in(db,owner.channel,owner.generation,owner.installation_binding,"2"*32,102)
        assert resets==[job["binding"]]
        assert db.execute("SELECT used FROM chat_decision_cards WHERE item=?",(proof["id"],)).fetchone()[0]==1
        assert db.execute("SELECT state FROM chat_action_intents WHERE id=?",(proof["id"],)).fetchone()[0]=="refused"


def test_pending_edit_requires_delivered_prompt_and_exact_reply_target(call_card,signed):
    _,owner,_,job,events,_,proof=call_card
    response=signed(DECIDE,{**wire(owner),"action":"call_edit","native":"call-native","proof":proof}).json()
    premature=signed("/internal/chat/message",{**wire(owner),"text":"Premature wording","want_receipt":True}).json()
    assert "delivered" in str(premature).lower() and not events
    acknowledge(signed,wire(owner),response)
    wrong=signed("/internal/chat/message",{**wire(owner),"text":"Wrong card wording","reply_to":"other-native","want_receipt":True}).json()
    assert "current edit prompt" in str(wrong) and not events


def test_expired_call_reference_survives_staging_an_unrelated_new_card(call_card,signed,monkeypatch):
    import services.chat_action_dispatch as dispatch
    from services.chat_call_action import BoundCall
    store,owner,_,job,events,_,proof=call_card
    now=int(time.time())+601
    monkeypatch.setattr(dispatch,"_now",lambda:now)
    monkeypatch.setattr(chat_approval,"_now",lambda:now)
    _heartbeat(store,owner,now)
    from pydantic import BaseModel
    class Inputs(BaseModel):
        value: str
    action=chat_actions.Action("fixture.retention","Fixture retention","No effect", "config.approve","config.approve",Inputs,True,5,lambda value:[],lambda person,inputs:None,lambda person,inputs:"Fixture")
    monkeypatch.setitem(chat_actions.ACTIONS,action.name,action)
    second=dispatch.issue(owner,owner.external_id,action.name,Inputs(value="fixture"))
    delivered(store,owner,second,"second-native")
    with store.transaction() as db:
        assert db.execute("SELECT 1 FROM chat_decision_cards WHERE item=?",(proof["id"],)).fetchone()
    refreshed=signed(DECIDE,{**wire(owner),"action":"call_refresh","native":"call-native","proof":proof}).json()
    assert refreshed["card"]["kind"]=="action_review" and events==[("refresh",)]


def test_review_command_reuses_live_confirmation_and_spends_expired_refresh(call_card,signed,monkeypatch):
    import services.chat_action_dispatch as dispatch
    store,owner,_,job,events,_,proof=call_card
    request={**wire(owner),"text":"/call review "+job["job_id"],"want_receipt":True}
    live=signed("/internal/chat/message",request).json()
    assert not live.get("card") and "current" in str(live).lower() and not events
    now=int(time.time())+601
    monkeypatch.setattr(dispatch,"_now",lambda:now)
    monkeypatch.setattr(chat_approval,"_now",lambda:now)
    _heartbeat(store,owner,now)
    expired=signed("/internal/chat/message",request).json()
    assert expired["card"]["kind"]=="action_review" and events==[("refresh",)]
    again=signed("/internal/chat/message",request).json()
    assert not again.get("card") and events==[("refresh",)]


def test_concurrent_same_version_review_mints_only_one_native_card(call_card):
    from concurrent.futures import ThreadPoolExecutor
    from services.chat_call_action import for_bound
    store,owner,_,job,events,_,proof=call_card
    job["version"]+=1;job["content_hash"]="d"*64
    with ThreadPoolExecutor(2) as pool:
        replies=list(pool.map(lambda _:for_bound(owner,owner.external_id,deepcopy(job)),range(2)))
    assert sum(bool(reply and reply[0].get("kind")=="card") for reply in replies)==1
    with store.transaction() as db:
        assert db.execute("SELECT count(*) FROM chat_action_intents WHERE name='call.place' AND state='draft'").fetchone()[0]==1


@pytest.mark.parametrize('state',['reserved','deferred','dispatching','observing','done'])
def test_new_boot_preserves_claimed_call_intent_recovery(call_card,monkeypatch,state):
    from src.core import oneshot_jobs as jobs
    from services.chat_call_flow import observe_boot_in
    store,owner,_,job,_,_,proof=call_card
    job.update(state='dispatching',claimed=100)
    resets=[]
    monkeypatch.setattr(jobs,'reset_unclaimed',lambda binding:resets.append(binding))
    with store.transaction() as db:
        db.execute('UPDATE chat_action_intents SET state=? WHERE id=?',(state,proof['id']))
        observe_boot_in(db,owner.channel,owner.generation,owner.installation_binding,'2'*32,int(time.time()))
        assert db.execute('SELECT state FROM chat_action_intents WHERE id=?',(proof['id'],)).fetchone()[0]==state
        assert resets==[job['binding']]


@pytest.mark.parametrize('claimed',[False,True])
def test_changed_channel_boot_bumps_call_epoch_and_preserves_claimed_recovery(call_card,monkeypatch,claimed):
    from src.core import oneshot_jobs as jobs
    from services.chat_call_flow import observe_boot_in
    store,owner,_,job,_,_,proof=call_card
    job.update(state='dispatching' if claimed else 'approved',claimed=100 if claimed else None)
    resets=[]
    def reset(binding):
        resets.append(binding)
        if not claimed:
            job.update(state='draft',version=job['version']+1)
    monkeypatch.setattr(jobs,'reset_unclaimed',reset)
    with store.transaction() as db:
        db.execute("UPDATE chat_action_intents SET state='dispatching' WHERE id=?",(proof['id'],))
        before=dict(db.execute('SELECT * FROM chat_action_intents WHERE id=?',(proof['id'],)).fetchone())
        observe_boot_in(db,owner.channel,owner.generation,owner.installation_binding,'9'*32,int(time.time()))
        assert resets==[job['binding']]
        after=dict(db.execute('SELECT * FROM chat_action_intents WHERE id=?',(proof['id'],)).fetchone())
        if claimed:
            assert after==before and job['state']=='dispatching' and job['claimed']==100
        else:
            assert after['state']=='refused' and 'The bot restarted. Review the call draft again' in after['result']
        observe_boot_in(db,owner.channel,owner.generation,owner.installation_binding,'9'*32,int(time.time()))
        assert len(resets)==1
