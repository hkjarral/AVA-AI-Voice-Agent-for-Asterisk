"""Natural restart request through real signed ingress and inert service fixtures."""
import pytest

from .test_apply import people, signed, wire, acknowledge
from .test_actions_model import model
from .installations import source


@pytest.mark.parametrize("refusal_time", [None, "immediate", "delayed"])
def test_signed_restart_waits_dispatches_once_and_delivers_verified_result(people, signed, monkeypatch, refusal_time):
    from api import system
    from services import chat_actions, chat_service_restart as restart, chat_action_dispatch as dispatch
    store, (person, _, __) = people
    action = restart.actions()["service.restart"]
    monkeypatch.setitem(chat_actions.ACTIONS, action.name, action)
    with store.transaction() as db:
        db.execute("INSERT INTO chat_action_switches VALUES(?,1,1)", (action.name,))
    state = {"id": "prior", "started": "2026-11-24T10:00:00Z", "running": True, "healthy": True}
    counts = {"active_calls": 1}
    monkeypatch.setattr(restart, "_container", lambda service: dict(state))
    monkeypatch.setattr(restart, "_calls", lambda: dict(counts))
    monkeypatch.setattr(restart, "_ready", lambda service, observed: observed["healthy"])
    calls = []
    refusal_reports = []
    reason = "Nothing was restarted. Active calls are in progress."
    def native(service, *, expected_identity, before_restart, on_refusal):
        refusal_reports.append(on_refusal)
        if refusal_time == "immediate":
            on_refusal(reason)
        before_restart()
        calls.append((service, expected_identity))
        return {"status": "success"}
    monkeypatch.setattr(system, "_restart_via_sdk", native)
    model(monkeypatch, {"name": action.name, "inputs": {"service": "admin_ui"}})
    now = [1800000000]
    monkeypatch.setattr(dispatch, "_now", lambda: now[0])
    identity = wire(person)
    payload = {**identity, "text": "Please restart Admin", "want_receipt": True}
    response = signed("/internal/chat/message", payload).json()
    if response.get("kind") == "text" and "stored" in response.get("text", ""):
        acknowledge(signed, identity, response)
        response = signed("/internal/chat/message", payload).json()
    assert response["card"]["kind"] == "action_review"
    native_ref = "901"
    for kind in ("check_delivery", "delivered"):
        assert signed("/internal/chat/message", {**identity, "kind": kind, "receipt": response["receipt"],
                                                 "native_ref": native_ref}).json()["accepted"]
    decision = {**identity, "native": native_ref, "action": "confirm"}
    initial = signed("/internal/chat/proposal-decision", decision).json()
    assert "Active calls" in str(initial) and not calls
    counts["active_calls"] = 0
    now[0] += dispatch.RETRY_SECONDS
    dispatch.recover()
    signed("/internal/chat/proposal-decision", decision)
    assert calls == [("admin_ui", ("prior", "2026-11-24T10:00:00Z"))]
    if refusal_time == "delayed":
        refusal_reports[0](reason)
    state["started"] = "2026-11-24T10:01:00Z"
    now[0] += dispatch.RETRY_SECONDS
    dispatch.recover()
    dispatch.recover()
    assert len(calls) == 1
    with store.transaction() as db:
        intent = db.execute("SELECT id,state FROM chat_action_intents WHERE name=?", (action.name,)).fetchone()
        assert intent["state"] == ("refused" if refusal_time else "done")
    exchange = lambda **cmd: signed("/internal/chat/deliveries", {"channel":"telegram", **source(), **cmd}).json()
    assert intent["id"] in [item["handle"] for item in exchange(op="list")["items"]]
    claim = exchange(op="claim", handle=intent["id"])
    message = exchange(op="attempt", receipt=claim["receipt"])
    assert message["destination"] == person.external_id
    assert (reason if refusal_time else "restart verified") in str(message["card"])
    assert exchange(op="finish", receipt=claim["receipt"], outcome="sent") == {"state":"sent"}
