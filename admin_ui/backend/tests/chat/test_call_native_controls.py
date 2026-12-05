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
    monkeypatch.setattr(jobs,"agent_row",lambda slug:{"tools_json":'["hangup_call","custom_tool"]'})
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
        ("Approve and call","confirm"),("Edit","call_edit"),("Cancel","cancel"),("Details","call_details")]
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
        assert db.execute("SELECT state FROM chat_action_intents WHERE id=?",(proof["id"],)).fetchone()[0]=="cancelled"


def test_edit_chooser_then_typed_greeting_preserves_message_and_replaces_original(call_card,signed):
    from services import chat_call_flow
    from services.chat_call_action import CallInput
    store,owner,_,job,events,_,proof=call_card
    response=signed(DECIDE,{**wire(owner),"action":"call_edit","native":"call-native","proof":proof}).json()
    assert "call_edit_fields" in str(response)
    acknowledge(signed,wire(owner),response)
    pending=chat_call_flow.pending_edit(owner,owner.external_id)
    assert pending and pending["content"]["message"]=="Fixture message"
    request={key:pending[key] for key in ("job_id","version","content_hash")}
    request.update(field="greeting",value="Hello from the test team")
    bound=chat_call_flow.apply_edit(owner,owner.external_id,CallInput.model_validate(request))
    assert bound.version==2 and job["content"]["message"]=="Fixture message"
    assert events==[("edit",{"greeting":"Hello from the test team"})]
    with store.transaction() as db:
        row=db.execute("SELECT state,notice FROM chat_action_intents WHERE id=?",(proof["id"],)).fetchone()
        assert tuple(row)==("replaced",None)
    assert "replaced" in str(signed(DECIDE,{**wire(owner),"action":"confirm","native":"call-native","proof":proof}).json()).lower()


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
        assert db.execute("SELECT state FROM chat_action_intents WHERE id=?",(proof["id"],)).fetchone()[0]=="draft"


def test_pending_edit_requires_delivered_prompt_and_does_not_swallow_normal_text(call_card,signed):
    from services import chat_call_flow
    _,owner,_,job,events,_,proof=call_card
    response=signed(DECIDE,{**wire(owner),"action":"call_edit","native":"call-native","proof":proof}).json()
    assert chat_call_flow.pending_edit(owner,owner.external_id) is None
    assert chat_call_flow.accept_edit(owner,owner.external_id,"What tools can it use?") is None
    assert not events
    acknowledge(signed,wire(owner),response)
    assert chat_call_flow.pending_edit(owner,owner.external_id)["field"] is None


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


def test_pending_edit_blocks_approval_without_consuming_cancel(call_card,signed):
    from services import chat_call_web
    store,owner,_,job,events,_,proof=call_card
    chat_call_web.remember(owner,owner.external_id,job)
    signed(DECIDE,{**wire(owner),"action":"call_edit","native":"call-native","proof":proof})
    blocked=signed(DECIDE,{**wire(owner),"action":"confirm","native":"call-native","proof":proof}).json()
    assert "being edited" in str(blocked)
    assert "being edited" in str(chat_call_web.approve(owner.on_behalf_of,job["job_id"],job["version"],job["content_hash"]))
    assert not events
    cancelled=signed(DECIDE,{**wire(owner),"action":"call_cancel","native":"call-native","proof":proof}).json()
    assert "cancelled" in str(cancelled).lower() and events==[("cancel",)]


def test_details_is_read_only_and_primary_card_keeps_instructions_hidden(call_card,signed):
    _,owner,_,job,events,card,proof=call_card
    assert [key for key,_ in card["card"]["fields"]]==["Number","Greeting","Message"]
    details=signed(DECIDE,{**wire(owner),"action":"call_details","native":"call-native","proof":proof}).json()
    assert "custom_tool" in str(details) and "Instructions" in str(details)
    assert not events and job["state"]=="draft"


def test_edit_releases_old_waiting_turn_and_new_edit_turn_has_own_intent(call_card,signed):
    from services import chat_memory,agent_turns
    store,owner,_,job,_,_,proof=call_card
    epoch=chat_memory.snapshot(owner,owner.external_id).epoch
    old=agent_turns.admit_turn(owner,epoch,"before-edit").turn
    with store.transaction() as db:
        db.execute("INSERT INTO agent_action_refs VALUES(?,?,'action','call.place','{}',0)",(proof["id"],old.turn_id))
        db.execute("UPDATE agent_turns SET state='awaiting' WHERE turn_id=?",(old.turn_id,))
        db.execute("UPDATE agent_investigations SET state='awaiting_approval' WHERE id=?",(old.investigation,))
    response=signed(DECIDE,{**wire(owner),"action":"call_edit","native":"call-native","proof":proof}).json()
    acknowledge(signed,wire(owner),response)
    fresh=agent_turns.admit_turn(owner,epoch,"edit-followup",{"text":"Change only the greeting"}).turn
    assert fresh.investigation!=old.investigation
    with store.transaction() as db:
        assert db.execute("SELECT declared_intent FROM agent_turns WHERE turn_id=?",(fresh.turn_id,)).fetchone()[0] is None
        assert db.execute("SELECT state FROM agent_turns WHERE turn_id=?",(old.turn_id,)).fetchone()[0]=="finished"
        assert not db.execute("SELECT 1 FROM agent_resumes WHERE ref_id=?",(proof["id"],)).fetchone()
        assert db.execute("SELECT state FROM chat_action_intents WHERE id=?",(proof["id"],)).fetchone()[0]=="draft"


def test_long_unicode_details_are_bounded_and_link_to_full_private_review(call_card,signed):
    _,owner,_,job,events,_,proof=call_card
    job["content"]["prompt"]="🙂"*9000
    details=signed(DECIDE,{**wire(owner),"action":"call_details","native":"call-native","proof":proof}).json()
    text=details["text"]
    assert len(text.encode("utf-16-le"))//2<4096
    assert "Details shortened" in text and "/ava-bot?draft="+job["job_id"]+"#calling" in text
    assert not events


def test_edit_field_buttons_bind_to_delivered_chooser_and_preserve_pending_field(call_card,signed):
    from services import chat_call_flow
    _,owner,other,_,events,_,proof=call_card
    chooser=signed(DECIDE,{**wire(owner),"action":"call_edit","native":"call-native","proof":proof}).json()
    for kind in ("check_delivery","delivered"):
        assert signed("/internal/chat/message",{**wire(owner),"kind":kind,"receipt":chooser["receipt"],"native_ref":"chooser-native"}).json()["accepted"]
    forged=signed(DECIDE,{**wire(other),"action":"call_edit_greeting","native":"chooser-native","proof":proof}).json()
    assert "Tell me" not in str(forged)
    selected=signed(DECIDE,{**wire(owner),"action":"call_edit_greeting","native":"chooser-native","proof":proof}).json()
    assert "greeting" in str(selected)
    acknowledge(signed,wire(owner),selected)
    assert chat_call_flow.pending_edit(owner,owner.external_id)["field"]=="greeting"
    assert not events


def test_details_redacts_credentials_from_saved_prompt(call_card,signed):
    _,owner,_,job,_,_,proof=call_card
    job["content"]["prompt"]="Internal password=secret-canary-4839. Give the approved update."
    details=signed(DECIDE,{**wire(owner),"action":"call_details","native":"call-native","proof":proof}).json()
    assert "secret-canary-4839" not in str(details) and "REDACTED" in str(details)


def test_prompt_edit_replaces_only_visible_extra_instruction_and_refuses_redaction(call_card,signed):
    from services import chat_call_action,chat_call_flow
    _,owner,_,job,events,_,proof=call_card
    chooser=signed(DECIDE,{**wire(owner),"action":"call_edit","native":"call-native","proof":proof}).json()
    acknowledge(signed,wire(owner),chooser)
    args={key:job[key] for key in ("job_id","version","content_hash")}
    bad=chat_call_action.prepare(owner,chat_call_action.CallInput(**args,field="prompt",value="Say [REDACTED]"),room=owner.external_id)
    assert "redaction" in bad.text.lower() and not events
    bound=chat_call_action.prepare(owner,chat_call_action.CallInput(**args,field="prompt",value="Also mention 9 AM."),room=owner.external_id)
    assert job["content"]["prompt"]=="Help"
    assert job["content"]["extra_instruction"]=="Also mention 9 AM."
    assert events==[("edit",{"extra_instruction":"Also mention 9 AM."})]
    assert ["Extra instruction","Also mention 9 AM."] in chat_call_action.preview(bound)


def test_keep_edit_restores_original_approval_and_original_cancel_still_cancels(call_card,signed,monkeypatch):
    from dataclasses import replace
    from services import chat_call_flow
    _,owner,_,job,events,_,proof=call_card
    entry=chat_actions.ACTIONS["call.place"]
    monkeypatch.setitem(chat_actions.ACTIONS,entry.name,replace(entry,execute=lambda *_:"Approved unchanged draft."))
    before=deepcopy(job["content"])
    chooser=signed(DECIDE,{**wire(owner),"action":"call_edit","native":"call-native","proof":proof}).json()
    acknowledge(signed,wire(owner),chooser)
    kept=chat_call_flow.keep_edit(owner,owner.external_id)
    assert "unchanged" in kept[0]["text"]
    assert chat_call_flow.pending_edit(owner,owner.external_id) is None
    assert job["content"]==before and not events
    approved=signed(DECIDE,{**wire(owner),"action":"confirm","native":"call-native","proof":proof}).json()
    assert "Approved unchanged" in str(approved)


def test_legacy_replacement_prompt_is_refused_by_native_and_web(call_card):
    from fastapi import HTTPException
    from services import chat_call_action,chat_call_web
    _,owner,_,job,events,_,_=call_card
    job["saved_prompt"]=0
    job["content"]["prompt"]="Old replacement instructions."
    chat_call_web.remember(owner,owner.external_id,job)
    assert "older draft" in chat_call_action.precheck(owner,chat_call_action._bound(job)).text
    with pytest.raises(HTTPException,match="older draft"):
        chat_call_web.approve(owner.on_behalf_of,job["job_id"],job["version"],job["content_hash"])
    assert not events


def test_keep_button_aborts_edit_but_original_cancel_still_cancels_whole_call(call_card,signed):
    from services import chat_call_flow
    _,owner,_,job,events,_,proof=call_card
    chooser=signed(DECIDE,{**wire(owner),"action":"call_edit","native":"call-native","proof":proof}).json()
    assert any(button["action"]=="call_edit_keep" for button in chooser["card"]["buttons"])
    for kind in ("check_delivery","delivered"):
        assert signed("/internal/chat/message",{**wire(owner),"kind":kind,"receipt":chooser["receipt"],"native_ref":"chooser-native"}).json()["accepted"]
    kept=signed(DECIDE,{**wire(owner),"action":"call_edit_keep","native":"chooser-native","proof":proof}).json()
    assert "unchanged" in str(kept) and not events
    assert chat_call_flow.pending_edit(owner,owner.external_id) is None
    cancelled=signed(DECIDE,{**wire(owner),"action":"call_cancel","native":"call-native","proof":proof}).json()
    assert "cancelled" in str(cancelled).lower() and events==[("cancel",)]
