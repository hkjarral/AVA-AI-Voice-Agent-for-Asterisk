"""A DM card needs its own approver; refusals retain useful, scoped guidance."""
from dataclasses import replace
from typing import Literal

import pytest
from pydantic import BaseModel, ConfigDict

from .test_apply import acknowledge, delivered, draft, people, signed, wire
from .test_actions_model import model
from services import chat_actions, chat_action_dispatch, chat_action_settings, chat_approval, chat_memory

MESSAGE = "/internal/chat/message"
DECIDE = "/internal/chat/proposal-decision"


class SampleInputs(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    item: Literal["owned", "foreign"]


@pytest.fixture
def sample(monkeypatch):
    events = []
    action = chat_actions.Action("fixture.operate", "Operate sample", "Changes the sample.",
        "calls.read", "config.approve", SampleInputs, True, None,
        lambda value:[["Item",value.item]],
        lambda person,value: None if value.item == "owned" else chat_action_dispatch.Refuse("Foreign item."),
        lambda person,value:events.append(value.item) or "Done.")
    monkeypatch.setitem(chat_actions.ACTIONS, action.name, action)
    return action, events


def test_signed_requester_without_approver_gets_guidance_without_card_or_intent(people, signed, sample, monkeypatch):
    store, (_, _, viewer) = people
    action, events = sample
    model(monkeypatch, {"name":action.name, "inputs":{"item":"owned"}})
    result = signed(MESSAGE,{**wire(viewer),"text":"Operate owned sample", "want_receipt":True}).json()
    assert result["kind"] == "text" and "administrator" in result["text"].lower()
    assert "linked direct chat" in result["text"] and "card" not in result
    assert not events
    with store.transaction() as db:
        assert db.execute("SELECT count(*) FROM chat_decision_cards").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM chat_action_intents").fetchone()[0] == 0
    assert not chat_action_dispatch.issue(viewer,viewer.external_id,action.name,SampleInputs(item="owned"))
    assert not chat_actions.request(viewer,viewer.external_id,action.name,{"item":"foreign"})


def test_signed_suspension_guidance_requires_exact_existing_native_card(people, signed, sample):
    store, (owner, other, _) = people
    action, events = sample
    _, proof = chat_actions.request(owner,owner.external_id,action.name,{"item":"owned"})
    delivered(store,owner,proof,"card-1")
    chat_action_settings.configure_master(False,expected=1,actor=owner.on_behalf_of)
    payload = {**wire(owner),"action":"confirm","native":"card-1","proof":proof}
    for wrong in ({**payload,"native":"guessed"}, {**payload,"proof":{**proof,"hash":"0"*64}},
                  {**payload,**wire(other)}, {**payload,"conversation_id":"another-room"}):
        reply = signed(DECIDE,wrong).json()
        assert "suspended" not in reply["text"].lower()
    result = signed(DECIDE,payload).json()
    assert "suspended by the administrator" in result["text"]
    assert "web Change History" in result["text"] and "receipt" not in result
    assert events == []
    with store.transaction() as db:
        assert db.execute("SELECT state FROM chat_action_intents WHERE id=?",(proof["id"],)).fetchone()[0] == "draft"
    # Fresh process/module reads use durable card bindings, never a cached authority.
    import importlib
    importlib.reload(chat_approval)
    assert "suspended" in signed(DECIDE,payload).json()["text"]
    with store.transaction() as db:
        db.execute("UPDATE accounts SET disabled=1 WHERE id=?",(owner.on_behalf_of.id,))
    assert "suspended" not in signed(DECIDE,payload).json()["text"]


def test_legacy_undo_has_scoped_suspension_guidance_and_web_undo_stays_available(draft, signed):
    from services.config_undo import undo_revision
    from services.revisions import Actor
    store, owner, proof = draft
    delivered(store,owner,proof,"apply-1")
    applied = chat_approval.decide(owner,owner.external_id,action="apply",native="apply-1",proof=proof)
    undo = {**proof,"action":"undo","version":applied["revision"]}
    delivered(store,owner,undo,"undo-1")
    chat_action_settings.configure_master(False,expected=1,actor=owner.on_behalf_of)
    result = signed(DECIDE,{**wire(owner),"action":"undo","native":"undo-1","proof":undo}).json()
    assert "suspended by the administrator" in result["text"] and "web Change History" in result["text"]
    assert undo_revision(undo["version"],Actor(owner.on_behalf_of.name,"user",owner.on_behalf_of.id)).ok


def test_action_card_keeps_only_original_typed_request_after_delivery(people, signed, sample, monkeypatch):
    store, (owner, _, _) = people
    action, _ = sample
    model(monkeypatch, {"name":action.name,"inputs":{"item":"owned"}})
    question = "Operate owned sample"
    payload = {**wire(owner),"text":question,"want_receipt":True}
    result = signed(MESSAGE,payload).json()
    assert result["kind"] == "card"
    assert not chat_memory.snapshot(owner,owner.external_id).turns
    acknowledge(signed,wire(owner),result)
    state = chat_memory.snapshot(owner,owner.external_id)
    assert state.turns[-1]["question"] == question
    assert state.turns[-1]["reply"] == "Showed the requested information."
    assert "Changes the sample" not in str(state.turns)
    import importlib
    importlib.reload(chat_memory)
    from services.chat_conversation import Conversation
    assert Conversation(owner,owner.external_id,chat_memory.snapshot(owner,owner.external_id)).operator_messages("Then translate it") == (question,"Then translate it")


def test_signed_rewrite_receipt_preserves_typed_target_for_translation_followup(draft, signed, monkeypatch):
    import copy
    import json
    from assistant import gate, runtime
    import assistant.settings
    from .test_apply import review
    from src.core.assistant_model import _validate
    store, owner, existing = draft
    # Complete the existing one-time sharing notice before preparing new drafts.
    review(signed,wire(owner),existing)
    configured = lambda **_: {"enabled":True,"provider":"fixture","model":"qualified","qualification":"c"*64}
    monkeypatch.setattr(runtime,"settings",configured)
    monkeypatch.setattr(assistant.settings,"settings",configured)
    monkeypatch.setattr(gate,"is_open",lambda *_:True)
    wires = []
    current = {"question":"Shorten the Desk greeting.","result":"Hi."}
    async def complete(body):
        _validate(body)
        wires.append(copy.deepcopy(body))
        if not body["tools"]:
            message = {"content":current["result"]}
        else:
            message = {"tool_calls":[{"id":"rewrite","name":"prepare_agent_text_update","arguments":{
                "slug":"desk","field":"greeting","instruction":current["question"]}}]}
        from admin_ui.backend.tests.assistant.draft_quote_fixtures import quote_completion
        if "tool_calls" in message:
            message["tool_calls"]=quote_completion(message["tool_calls"],body,declare_intent=True)
        return {"provider":"fixture","model":"qualified","qualification":"c"*64,
                "model_binding":"a"*64,"message":{"role":"assistant",**message}}
    monkeypatch.setattr(runtime,"_complete",complete)
    first = signed(MESSAGE,{**wire(owner),"text":current["question"],"want_receipt":True}).json()
    assert first["card"]["kind"] == "proposal_review"
    acknowledge(signed,wire(owner),first)
    state = chat_memory.snapshot(owner,owner.external_id)
    turn = next(turn for turn in state.turns if turn["question"] == current["question"])
    assert turn["reply"] == "Showed referenced items." and turn["refs"][0]["kind"] == "proposal"
    assert "Hi." not in json.dumps(state.turns)
    current.update(question="Switch it to Spanish.",result="Bienvenido.")
    second = signed(MESSAGE,{**wire(owner),"text":current["question"],"want_receipt":True}).json()
    assert second["card"]["kind"] == "proposal_review"
    rewrite = next(body for body in reversed(wires) if not body["tools"])
    words = json.loads(rewrite["messages"][-1]["content"])["operator_messages"]
    assert "Shorten the Desk greeting." in words and words[-1] == current["question"]
    assert "Bienvenido." in str(second["card"]["fields"])


@pytest.mark.parametrize("question", ["remember change Desk greeting to NOTE_CANARY", "password=SECRET_CANARY", "/apply SECRET_CANARY"])
def test_proposal_references_never_retain_note_commands_or_secrets(people, question):
    from services.chat_conversation import Conversation
    store, (owner, _, _) = people
    state = chat_memory.snapshot(owner,owner.external_id)
    conversation = Conversation(owner,owner.external_id,state,retain_operator_request=True)
    conversation.remember_ref("proposal","a"*32)
    kept, reply = conversation.retained_text(question,"BOT_CANARY",card={"kind":"card"})
    assert kept == ""
    assert chat_memory.append(owner,owner.external_id,state.epoch,question,"BOT_CANARY",conversation.refs)
    saved = chat_memory.snapshot(owner,owner.external_id)
    assert saved.turns[-1]["question"] == "" and "CANARY" not in str(saved.turns)
    with store.transaction() as db:
        db.execute("UPDATE accounts SET disabled=1 WHERE id=?",(owner.on_behalf_of.id,))
    assert not Conversation(owner,owner.external_id,saved).operator_messages("ok do it")[:-1]


@pytest.mark.parametrize("block", ["individual_switch", "expired_card", "removed_approver"])
def test_suspension_does_not_explain_other_authority_failures(people,signed,sample,block):
    store, (owner, _, _) = people
    action, _ = sample
    _, proof = chat_actions.request(owner,owner.external_id,action.name,{"item":"owned"})
    delivered(store,owner,proof,"scoped-card")
    chat_action_settings.configure_master(False,expected=1,actor=owner.on_behalf_of)
    if block == "individual_switch":
        chat_action_settings.configure_action(action.name,False,expected=1,actor=owner.on_behalf_of)
    else:
        with store.transaction() as db:
            if block == "expired_card":
                db.execute("UPDATE chat_decision_cards SET expires=0")
            else:
                db.execute("UPDATE accounts SET disabled=1 WHERE id=?",(owner.on_behalf_of.id,))
    result = signed(DECIDE,{**wire(owner),"action":"confirm","native":"scoped-card","proof":proof}).json()
    assert "suspended" not in result["text"] and "receipt" not in result


def test_config_reads_keep_typed_mutation_request_but_call_content_still_drops_it(people):
    from services.chat_conversation import Conversation
    _, (owner, _, _) = people
    state = chat_memory.snapshot(owner,owner.external_id)
    conversation = Conversation(owner,owner.external_id,state,retain_operator_request=True)
    question = "Shorten the Desk greeting."
    conversation.observed("list_agents",{"agents":[{"greeting":"PRIVATE_CONFIG"}]},{})
    assert conversation.retained_text(question,"PRIVATE_CONFIG",card={"kind":"card"}) == (question,"Showed the requested information.")
    conversation.observed("get_call",{"found":True},{"call_id":"private-call"})
    assert conversation.retained_text(question,"CALL_CANARY",card={"kind":"card"}) == ("","Showed the requested information.")


def test_signed_rewrite_changes_current_agent_and_accepts_clarification(draft, signed, monkeypatch):
    import json
    from agents_store import AgentsStore
    from assistant import gate, runtime
    import assistant.settings
    from .test_apply import review
    from src.core.assistant_model import _validate
    store, owner, existing = draft
    review(signed, wire(owner), existing)
    with AgentsStore() as db:
        db.create(display_name="Sales", slug="sales", provider="local", prompt="Help", greeting="Hello")
    configured = lambda **_: {"enabled":True,"provider":"fixture","model":"qualified","qualification":"c"*64}
    monkeypatch.setattr(runtime,"settings",configured)
    monkeypatch.setattr(assistant.settings,"settings",configured)
    monkeypatch.setattr(gate,"is_open",lambda *_:True)
    current = {}
    wires = []
    async def complete(body):
        _validate(body)
        wires.append(body)
        message = {"content":"Hi."} if not body["tools"] else {"tool_calls":[{
            "id":"rewrite", "name":"prepare_agent_text_update", "arguments":{
                "slug":current["slug"], "field":"greeting", "instruction":current.get("instruction",current["question"])}}]}
        from admin_ui.backend.tests.assistant.draft_quote_fixtures import quote_completion
        if "tool_calls" in message:
            message["tool_calls"]=quote_completion(message["tool_calls"],body,declare_intent=True)
        return {"provider":"fixture","model":"qualified","qualification":"c"*64,
                "model_binding":"a"*64,"message":{"role":"assistant",**message}}
    monkeypatch.setattr(runtime,"_complete",complete)
    for question, slug in (("Shorten the Desk greeting.","desk"),
                           ("Now shorten the Sales greeting.","sales"),
                           ("Shorten the Desk or Sales greeting.","sales"), ("Sales","sales")):
        current.update(question=question, slug=slug, instruction="Shorten the Desk or Sales greeting." if question == "Sales" else question)
        response = signed(MESSAGE,{**wire(owner),"text":question,"want_receipt":True}).json()
        if " or " in question:
            assert not response.get("card") and "Desk" in response["text"] and "Sales" in response["text"]
            acknowledge(signed,wire(owner),response)
        else:
            assert response.get("card",{}).get("kind") == "proposal_review", (question,response)
            acknowledge(signed,wire(owner),response)
    clean = next(body for body in reversed(wires) if not body["tools"])
    assert json.loads(clean["messages"][-1]["content"])["operator_messages"][-1] == "Sales"
