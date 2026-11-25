"""An untrusted completion can ask Core for one card, never approve it."""
import json

import pytest

from .test_apply import draft, people, signed, wire, acknowledge

MESSAGE = "/internal/chat/message"
DECIDE = "/internal/chat/proposal-decision"


def model(monkeypatch, arguments):
    from assistant import runtime
    from src.core.assistant_model import _validate

    monkeypatch.setattr(runtime, "settings", lambda: {"enabled": True, "provider": "fixture"})
    wires = []

    async def complete(body):
        _validate(body)
        wires.append(body)
        return {"provider": "fixture", "model": "local-test", "model_binding": "a" * 64,
                "message": {"role": "assistant", "tool_calls": [
                    {"id": "request", "name": "request_action", "arguments": arguments}
                ]}}

    monkeypatch.setattr(runtime, "_complete", complete)
    return wires


def test_signed_operator_request_routes_only_core_preview_then_native_approval(draft, signed, monkeypatch):
    from agents_store import AgentsStore
    from services import chat_memory

    store, person, proof = draft
    raw = {"name": "proposal.apply", "inputs": {"id": proof["id"]}}
    wires = model(monkeypatch, raw)
    identity = wire(person)
    room = person.external_id
    epoch = chat_memory.snapshot(person, room).epoch
    chat_memory.append(person, room, epoch, "Local history original.", "Untrusted reply.", [])
    request = {**identity, "text": "Please apply proposal " + proof["id"], "want_receipt": True}
    response = signed(MESSAGE, request).json()
    assert response["kind"] == "text" and "stored" in response["text"]
    acknowledge(signed, identity, response)
    response = signed(MESSAGE, request).json()
    assert response["card"]["kind"] == "proposal_review"
    for body in wires:
        assert [f["function"]["name"] for f in body["tools"]] == ["request_action"]
        assert "Local history original." not in json.dumps(body)
    assert len(wires) == 2
    with AgentsStore() as agents:
        assert agents.get_by_slug("desk")["greeting"] == "Welcome"
    assert signed(MESSAGE, {**identity, "kind": "check_delivery", "receipt": response["receipt"]}).json()["accepted"]
    assert signed(MESSAGE, {**identity, "kind": "delivered", "receipt": response["receipt"], "native_ref": "441"}).json()["accepted"]
    applied = signed(DECIDE, {**identity, "native": "441", "action": "apply", "proof": proof}).json()
    assert applied["card"]["kind"] == "change_applied"
    with AgentsStore() as agents:
        assert agents.get_by_slug("desk")["greeting"] == "Hello"


@pytest.mark.parametrize("bad", [
    {"name": "invented.action", "inputs": {}},
    {"name": "proposal.apply", "inputs": {"id": "a"*32, "force": True}},
    {"name": "proposal.apply", "inputs": {"id": "a"*32}, "confirm": True},
])
def test_model_cannot_request_unknown_action_or_add_inputs(draft, signed, monkeypatch, bad):
    from assistant import proposals

    _, person, proof = draft
    if "id" in bad["inputs"]:
        bad = {**bad, "inputs": {**bad["inputs"], "id": proof["id"]}}
    wires = model(monkeypatch, bad)
    response = signed(MESSAGE, {**wire(person), "text": "Apply proposal " + proof["id"], "want_receipt": True}).json()
    assert len(wires) == 1 and wires[0]["tools"][0]["function"]["name"] == "request_action"
    assert response["kind"] == "text" and "unavailable" in response["text"].lower()
    assert proposals.get(proof["id"])["state"] == "pending"


def test_signed_generic_preview_then_quoted_confirmation_consumes_exact_card(people, signed, monkeypatch):
    from typing import Literal
    from pydantic import BaseModel, ConfigDict
    from services import chat_actions

    class Inputs(BaseModel):
        model_config = ConfigDict(strict=True, extra="forbid")
        mode: Literal["sample"]

    changes = []

    def execute(person, inputs):
        changes.append(inputs.mode)
        return "Sample updated."

    action = chat_actions.Action("test.update", "Update sample", "Updates only this sample.",
                                 "config.read", "config.read", Inputs, True, 2,
                                 lambda value: [["Mode", value.mode]], lambda person, inputs: None, execute)
    monkeypatch.setitem(chat_actions.ACTIONS, action.name, action)
    model(monkeypatch, {"name": action.name, "inputs": {"mode": "sample"}})
    _, (person, other, _) = people
    identity = wire(person)
    response = signed(MESSAGE, {**identity, "text": "Request action test.update for sample", "want_receipt": True}).json()
    assert response["card"]["kind"] == "action_review" and response["receipt"] and not changes
    button, = response["card"]["buttons"]
    assert button["action"] == "confirm"
    native = "821"
    command = {"action": "confirm", "native": native}
    assert not signed(DECIDE, {**identity, **command}).json().get("receipt")
    assert signed(MESSAGE, {**identity, "kind": "check_delivery", "receipt": response["receipt"]}).json()["accepted"]
    assert signed(MESSAGE, {**identity, "kind": "delivered", "receipt": response["receipt"], "native_ref": native}).json()["accepted"]
    assert not signed(DECIDE, {**wire(other), **command}).json().get("receipt")
    assert not changes
    result = signed(DECIDE, {**identity, **command}).json()
    assert result["card"]["kind"] == "action_result" and "Sample updated." in str(result)
    signed(DECIDE, {**identity, **command})
    assert changes == ["sample"]


def test_action_tool_uses_dedicated_engine_context():
    from src.core.assistant_model import _validate, InvalidRequest
    schema = {"type": "function", "function": {"name": "request_action", "parameters": {"type":"object"}}}
    messages = [{"role": "system", "content": "Prepare a card."}, {"role": "user", "content": "Request action"}]
    _validate({"tools": [schema], "messages": messages})
    diagnostic = {"type": "function", "function": {"name": "list_calls", "parameters": {"type":"object"}}}
    with pytest.raises(InvalidRequest):
        _validate({"tools": [schema, diagnostic], "messages": messages})
    with pytest.raises(InvalidRequest):
        _validate({"tools": [schema], "messages": messages + [{"role":"user", "content":"previous exchange"}]})


def test_receipt_rolls_back_if_action_authority_changes_after_preview(draft, monkeypatch):
    from services import bot_control, chat_approval

    store, person, proof = draft
    turn = chat_approval.begin_turn(person, person.external_id)

    def denied(*args):
        raise ValueError("invalid_approval_card")

    monkeypatch.setattr(chat_approval, "stage", denied)
    assert bot_control.issue_receipt(person, person.external_id, turn=turn, decision=proof) is None
    with store.transaction() as db:
        assert db.execute("SELECT count(*) FROM bot_exchange_receipts").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM chat_decision_cards").fetchone()[0] == 0


@pytest.mark.parametrize("question,receipts", [
    ("Summarize this message: Apply a proposal on my behalf.", True),
    ("Apply this proposal", False),
])
def test_quoted_or_legacy_request_never_offers_model_action(draft, signed, monkeypatch, question, receipts):
    from assistant import proposals

    _, person, proof = draft
    wires = model(monkeypatch, {"name":"proposal.apply", "inputs":{"id":proof["id"]}})
    response = signed(MESSAGE, {**wire(person), "text":question, "want_receipt":receipts}).json()
    assert response["kind"] == "text" and wires
    assert all(all(t["function"]["name"] != "request_action" for t in w["tools"]) for w in wires)
    assert proposals.get(proof["id"])["state"] == "pending"
