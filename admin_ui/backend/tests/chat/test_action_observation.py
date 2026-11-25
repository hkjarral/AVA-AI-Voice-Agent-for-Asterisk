from dataclasses import replace

import pytest

from services import chat_actions, chat_action_dispatch as dispatch, chat_approval
from .test_actions_dispatch import Inputs, fixture, press
from .test_authority import site


class Snapshot(Inputs):
    prior_start: str


def test_only_core_can_bind_a_snapshot_and_confirmation_reuses_it(fixture, monkeypatch):
    store, person, base, _, _ = fixture
    evidence = ["original"]
    seen = []

    def prepare(actor, public, *, room=None):
        return Snapshot(component=public.component, prior_start=evidence[0])

    action = replace(
        base,
        prepare=prepare,
        bound_inputs=Snapshot,
        preview=lambda bound: [["Prior start", bound.prior_start]],
        execute=lambda actor, bound: seen.append(bound.prior_start) or "Applied.",
    )
    monkeypatch.setitem(chat_actions.ACTIONS, action.name, action)
    assert not chat_actions.request(
        person, "desk", action.name, {"component": "sample", "prior_start": "forged"}
    )
    assert not dispatch.issue(
        person, "desk", action.name, {"component": "sample", "prior_start": "forged"}
    )
    result, ref = chat_actions.request(
        person, "desk", action.name, {"component": "sample"}
    )
    assert ["Prior start", "original"] in result["card"]["fields"]
    with store.transaction() as db:
        turn = chat_approval._advance(
            db, chat_approval._scope(person, "desk"), person.link_id, "desk"
        )
        chat_approval.stage(db, person, "desk", "one", turn, ref)
        chat_approval.displayed(db, person, "desk", "one", "native")
    evidence[0] = "different"
    assert "Applied" in str(press(fixture, ref))
    assert seen == ["original"]


@pytest.mark.parametrize("crash,healthy", [(False, True), (True, True), (False, False)])
def test_intent_observed_after_dispatch_never_reissued(
    fixture, monkeypatch, crash, healthy
):
    from .test_actions_dispatch import card

    store, _, old, events, _ = fixture
    now = [1800000000]
    fresh = []

    def execute(actor, bound):
        events.append("sent")
        if crash:
            raise KeyboardInterrupt
        return dispatch.AwaitingEvidence(
            "Restart requested. Checking Home for the result."
        )

    action = replace(
        old,
        execute=execute,
        observe=lambda bound: "Restart verified." if fresh else None,
    )
    monkeypatch.setitem(chat_actions.ACTIONS, action.name, action)
    monkeypatch.setattr(dispatch, "_now", lambda: now[0])
    ref = card((store, fixture[1], action, events, fixture[4]))
    if crash:
        with pytest.raises(KeyboardInterrupt):
            press(fixture, ref)
    else:
        assert "Restart requested" in str(press(fixture, ref))
    dispatch.recover()
    if healthy:
        fresh.append(True)
        now[0] += dispatch.RETRY_SECONDS
    else:
        now[0] += dispatch.WAIT_SECONDS + 1
    dispatch.recover()
    dispatch.recover()
    with store.transaction() as db:
        row = db.execute(
            "SELECT state,result,notice FROM chat_action_intents WHERE id=?",
            (ref["id"],),
        ).fetchone()
    assert row["state"] == ("done" if healthy else "unknown")
    assert row["notice"] == "due"
    assert events == ["sent"]


def test_quote_shown_on_the_action_is_part_of_the_approval_proof(fixture):
    store, actor, action, _, _ = fixture
    result, proof = chat_actions.request(
        actor,
        "desk",
        action.name,
        {"component": "sample"},
        operator_quotes={"inputs.component": "sample"},
    )
    assert any(
        key.startswith("You said") and text == "sample"
        for key, text in result["card"]["fields"]
    )
    assert dispatch.load(actor, "desk", proof) == (action, Inputs(component="sample"))
    with store.transaction() as db:
        db.execute(
            "UPDATE chat_action_intents SET payload=replace(payload, ?, ?) WHERE id=?",
            (
                '"inputs.component":"sample"',
                '"inputs.component":"elsewhere"',
                proof["id"],
            ),
        )
    assert not dispatch.load(actor, "desk", proof)
