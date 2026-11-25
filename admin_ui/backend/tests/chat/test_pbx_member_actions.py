"""Real Stage 4 issue/delivery/approval/claim; PBX effects are inert fixtures."""

from dataclasses import replace
import time
import pytest
from services import (
    chat_actions,
    chat_action_settings,
    chat_action_dispatch as dispatch,
    chat_approval,
)
from services import chat_pbx_member_actions as member
from .test_apply import people, signed, wire


@pytest.fixture
def operations(people, monkeypatch):
    store, (admin, _, viewer) = people
    for name, action in member.actions().items():
        monkeypatch.setitem(chat_actions.ACTIONS, name, action)
    calls = []
    state = {"before": False, "uniqueid": "1732500000.17", "instance": "a" * 64,
             "state": "Ringing", "duration_seconds": 22320, "caller_masked": "No caller reported", "caller_hash": "b" * 64}

    def helper(req, *, uid=None, gid=None):
        calls.append(req)
        if req["op"] == "member_inspect":
            proof = {
                "operation": req["operation"],
                "instance": state["instance"],
                "version": "20.20.1",
                **req["inputs"],
            }
            if req["operation"] == "hangup":
                proof.update(uniqueid=state["uniqueid"], state=state["state"],
                    duration_seconds=state["duration_seconds"], observed_at=int(time.time()),
                    caller_masked=state["caller_masked"], caller_hash=state["caller_hash"], risk_ack=False)
            else:
                proof.update(
                    before=state["before"],
                    member_hash="b" * 64,
                    member_epoch=1732500000,
                    pause_epoch=1732500001 if state["before"] else None,
                    pause_reason_hash="c" * 64 if state["before"] else None,
                )
            return {"ok": True, "result": {"proof": proof}}, 991, 990
        if req["op"] == "member_execute":
            if req["proof"]["operation"] == "queue_pause":
                state["before"] = req["proof"]["paused"]
            return (
                {
                    "ok": True,
                    "result": {
                        "dispatched": True,
                        "verified": True,
                        "state": (
                            "ended"
                            if req["proof"]["operation"] == "hangup"
                            else "paused" if state["before"] else "unpaused"
                        ),
                    },
                },
                991,
                990,
            )
        return {"ok": True, "result": {"state": "ended"}}, 991, 990

    monkeypatch.setattr(member, "_call", helper)
    monkeypatch.setattr(member, "_fence", lambda: None)
    return store, admin, viewer, calls, state


def enable(operations, name):
    chat_action_settings.configure_action(
        name, True, expected=1, actor=operations[1].on_behalf_of
    )


def card(operations, name, inputs, native="card"):
    store, admin, *_ = operations
    result = chat_actions.request(admin, admin.external_id, name, inputs)
    assert result
    _, proof = result
    with store.transaction() as db:
        turn = chat_approval._advance(
            db,
            chat_approval._scope(admin, admin.external_id),
            admin.link_id,
            admin.external_id,
        )
        chat_approval.stage(
            db, admin, admin.external_id, "receipt-" + native, turn, proof
        )
        chat_approval.displayed(
            db, admin, admin.external_id, "receipt-" + native, native
        )
    return proof


def test_disabled_viewer_group_and_missing_content_grants_never_probe(operations):
    _, admin, viewer, calls, _ = operations
    for name in member.actions():
        assert not chat_actions.ACTIONS[name].default_enabled
        assert (
            chat_actions.request(
                admin,
                admin.external_id,
                name,
                (
                    {"channel": "PJSIP/test-00000001"}
                    if name.endswith("hangup")
                    else {"queue": "support", "member": "PJSIP/100", "paused": True}
                ),
            )
            is None
        )
    enable(operations, "pbx.channel_hangup")
    for actor in (
        viewer,
        replace(admin, audience="counts", group_id="crew"),
        replace(admin, capabilities=frozenset({"config.approve", "calls.read"})),
    ):
        assert (
            chat_actions.request(
                actor,
                actor.external_id,
                "pbx.channel_hangup",
                {"channel": "PJSIP/test-00000001"},
            )
            is None
        )
    assert calls == []


def test_direct_prepared_execute_without_approval_cannot_mutate(operations):
    _, admin, _, calls, _ = operations
    enable(operations, "pbx.channel_hangup")
    bound = member.prepare(admin, member.HangupInput(channel="PJSIP/test-00000001"))
    assert isinstance(member.execute(admin, bound), dispatch.Refuse)
    assert all(req["op"] != "member_execute" for req in calls)


def test_native_card_dispatches_once_and_changed_channel_uid_refuses(operations):
    store, admin, _, calls, state = operations
    enable(operations, "pbx.channel_hangup")
    proof = card(operations, "pbx.channel_hangup", {"channel": "PJSIP/test-00000001"})
    result = dispatch.decide(
        admin, admin.external_id, action="confirm", native="card", proof=proof
    )
    assert result and "no longer lists" in str(result)
    dispatch.decide(
        admin, admin.external_id, action="confirm", native="card", proof=proof
    )
    assert sum(req["op"] == "member_execute" for req in calls) == 1
    second = card(
        operations,
        "pbx.channel_hangup",
        {"channel": "PJSIP/test-00000001"},
        native="second",
    )
    state["uniqueid"] = "1732500000.18"
    response = dispatch.decide(
        admin, admin.external_id, action="confirm", native="second", proof=second
    )
    assert "changed" in str(response).lower()
    assert sum(req["op"] == "member_execute" for req in calls) == 1


def test_queue_state_is_explicit_and_disabled_master_revokes_card(operations):
    _, admin, _, calls, _ = operations
    enable(operations, "pbx.queue_member_pause")
    proof = card(
        operations,
        "pbx.queue_member_pause",
        {"queue": "support", "member": "PJSIP/100", "paused": True},
    )
    chat_action_settings.configure_master(False, expected=1, actor=admin.on_behalf_of)
    dispatch.decide(
        admin, admin.external_id, action="confirm", native="card", proof=proof
    )
    assert not any(req["op"] == "member_execute" for req in calls)


def test_exact_case_sensitive_operands_are_grounded_in_verbatim_operator_words(
    operations,
):
    from assistant.draft_grounding import verified_quotes

    args = {
        "name": "pbx.channel_hangup",
        "inputs": {"channel": "PJSIP/Test-00000001"},
        "operator_quotes": {"name": "Hang up", "inputs.channel": "PJSIP/Test-00000001"},
    }
    assert verified_quotes(
        "request_action", args, ("Hang up PJSIP/Test-00000001",), directory=[]
    )
    assert (
        verified_quotes(
            "request_action", args, ("Hang up pjsip/test-00000001",), directory=[]
        )
        is None
    )
    args["operator_quotes"]["inputs.channel"] = "pjsip/test-00000001"
    assert (
        verified_quotes(
            "request_action", args, ("Hang up pjsip/test-00000001",), directory=[]
        )
        is None
    )
    queue = {
        "name": "pbx.queue_member_pause",
        "inputs": {"queue": "Support", "member": "PJSIP/100", "paused": True},
        "operator_quotes": {
            "name": "Pause",
            "inputs.queue": "Support",
            "inputs.member": "PJSIP/100",
            "inputs.paused": "Pause",
        },
    }
    assert verified_quotes(
        "request_action", queue, ("Pause PJSIP/100 in Support",), directory=[]
    )
    assert (
        verified_quotes(
            "request_action", queue, ("Pause PJSIP/100 in support",), directory=[]
        )
        is None
    )


def test_crash_recovery_observes_without_reissuing_native_command(
    operations, monkeypatch
):
    store, admin, _, calls, _ = operations
    enable(operations, "pbx.channel_hangup")
    original = member._call

    def pending(req, **kwargs):
        reply, uid, gid = original(req, **kwargs)
        if req["op"] == "member_execute":
            reply = {
                "ok": True,
                "result": {"dispatched": True, "verified": False, "state": "unknown"},
            }
        return reply, uid, gid

    monkeypatch.setattr(member, "_call", pending)
    proof = card(operations, "pbx.channel_hangup", {"channel": "PJSIP/test-00000001"})
    first = dispatch.decide(
        admin, admin.external_id, action="confirm", native="card", proof=proof
    )
    assert "cannot yet confirm" in str(first)
    with store.transaction() as db:
        db.execute(
            "UPDATE chat_action_intents SET state='dispatching',next_check=0 WHERE id=?",
            (proof["id"],),
        )
    dispatch.recover()
    dispatch.recover()
    with store.transaction() as db:
        assert (
            db.execute(
                "SELECT state FROM chat_action_intents WHERE id=?", (proof["id"],)
            ).fetchone()[0]
            == "done"
        )
    assert sum(req["op"] == "member_execute" for req in calls) == 1


def test_two_queue_cards_for_same_prior_state_do_not_toggle_or_reissue(operations):
    _, admin, _, calls, _ = operations
    enable(operations, "pbx.queue_member_pause")
    data = {"queue": "support", "member": "PJSIP/100", "paused": True}
    first = card(operations, "pbx.queue_member_pause", data, native="first")
    second = card(operations, "pbx.queue_member_pause", data, native="second")
    dispatch.decide(
        admin, admin.external_id, action="confirm", native="first", proof=first
    )
    response = dispatch.decide(
        admin, admin.external_id, action="confirm", native="second", proof=second
    )
    assert "changed" in str(response).lower()
    assert sum(req["op"] == "member_execute" for req in calls) == 1


@pytest.mark.parametrize(
    "name,inputs,words",
    [
        (
            "pbx.channel_hangup",
            {"channel": "PJSIP/test-00000001"},
            "Please hang up PJSIP/test-00000001",
        ),
        (
            "pbx.queue_member_pause",
            {"queue": "support", "member": "PJSIP/100", "paused": True},
            "Please pause PJSIP/100 in queue support",
        ),
    ],
)
def test_signed_natural_request_and_delivered_native_approval_use_same_bound_intent(
    operations, signed, monkeypatch, name, inputs, words
):
    from .test_actions_model import model

    _, admin, _, calls, _ = operations
    enable(operations, name)
    model(monkeypatch, {"name": name, "inputs": inputs})
    identity = wire(admin)
    response = signed(
        "/internal/chat/message", {**identity, "text": words, "want_receipt": True}
    ).json()
    assert response["card"]["kind"] == "action_review" and response["receipt"]
    if inputs.get("confirm_risk"):
        text = str(response["card"]["fields"])
        assert "Connected" in text and "40 s" in text and "0199" in text
        assert "Connected-call risk confirmed" in text
    assert not any(req["op"] == "member_execute" for req in calls)
    native = "native-pbx-approved"
    signed(
        "/internal/chat/message",
        {**identity, "kind": "check_delivery", "receipt": response["receipt"]},
    )
    signed(
        "/internal/chat/message",
        {
            **identity,
            "kind": "delivered",
            "receipt": response["receipt"],
            "native_ref": native,
        },
    )
    result = signed(
        "/internal/chat/proposal-decision",
        {**identity, "action": "confirm", "native": native},
    ).json()
    assert result["card"]["kind"] == "action_result"
    assert (
        ("verified" in str(result).lower())
        if name.endswith("pause")
        else ("no longer lists" in str(result))
    )
    signed(
        "/internal/chat/proposal-decision",
        {**identity, "action": "confirm", "native": native},
    )
    assert sum(req["op"] == "member_execute" for req in calls) == 1


def test_durable_effect_claim_prevents_reentry_while_dispatch_row_still_dispatching(
    operations, monkeypatch
):
    _, admin, _, calls, _ = operations
    enable(operations, "pbx.channel_hangup")
    original = member._call

    def pending(req, **kwargs):
        reply, uid, gid = original(req, **kwargs)
        if req["op"] == "member_execute":
            reply = {
                "ok": True,
                "result": {"dispatched": True, "verified": False, "state": "unknown"},
            }
        return reply, uid, gid

    monkeypatch.setattr(member, "_call", pending)
    action = chat_actions.ACTIONS["pbx.channel_hangup"]

    def twice(person, inputs):
        first = member.execute(person, inputs)
        second = member.execute(person, inputs)
        assert isinstance(first, dispatch.AwaitingEvidence) and isinstance(
            second, dispatch.AwaitingEvidence
        )
        return first

    monkeypatch.setitem(
        chat_actions.ACTIONS, action.name, replace(action, execute=twice)
    )
    proof = card(operations, action.name, {"channel": "PJSIP/test-00000001"})
    dispatch.decide(
        admin, admin.external_id, action="confirm", native="card", proof=proof
    )
    assert sum(req["op"] == "member_execute" for req in calls) == 1


def test_real_registry_contains_both_disabled_member_actions():
    for name, model in (
        ("pbx.channel_hangup", member.HangupInput),
        ("pbx.queue_member_pause", member.QueueInput),
    ):
        action = chat_actions.ACTIONS[name]
        assert action.inputs is model and action.bound_inputs is member.BoundInput
        assert action.default_enabled is False and action.daily_ceiling == 5
        assert (
            action.request_capability == action.approve_capability == "config.approve"
        )


def test_recent_connected_call_requires_exact_specific_risk_not_generic_approval(operations):
    from pbx_helper.action_evidence import risk_confirmation
    _, admin, _, calls, state = operations
    enable(operations, 'pbx.channel_hangup')
    state.update(state='Up', duration_seconds=40, caller_masked='+1 … 0199')
    request = member.HangupInput(channel='PJSIP/test-00000001')
    refused = member.prepare(admin, request)
    assert isinstance(refused, dispatch.Refuse)
    line = risk_confirmation({'channel': request.channel, 'uniqueid':state['uniqueid'],
                              'caller_masked':state['caller_masked']})
    assert line in str(refused)
    assert isinstance(member.prepare(admin, member.HangupInput(channel=request.channel, confirm_risk='ok do it')), dispatch.Refuse)
    bound = member.prepare(admin, member.HangupInput(channel=request.channel, confirm_risk=line))
    assert isinstance(bound, member.BoundInput) and bound.proof.risk_ack is True
    shown = str(member.preview(bound))
    assert 'connected' in shown.lower() and '40 s' in shown and '0199' in shown
    assert not any(req['op']=='member_execute' for req in calls)
    state['caller_hash'] = 'c' * 64
    assert isinstance(member.precheck(admin, bound), dispatch.Refuse)


def test_ringing_becomes_connected_or_age_resets_requires_fresh_review(operations):
    _, admin, _, _, state = operations
    enable(operations, 'pbx.channel_hangup')
    bound = member.prepare(admin, member.HangupInput(channel='PJSIP/test-00000001'))
    state['state'] = 'Up'
    assert isinstance(member.precheck(admin, bound), dispatch.Refuse)
    state['state'] = 'Ringing'; state['duration_seconds'] = 3
    assert isinstance(member.precheck(admin, bound), dispatch.Refuse)


def test_specific_risk_operand_requires_verbatim_operator_words_and_native_approval(operations):
    from assistant.draft_grounding import verified_quotes
    from pbx_helper.action_evidence import risk_confirmation
    _, admin, _, calls, state = operations
    enable(operations, 'pbx.channel_hangup')
    state.update(state='Up', duration_seconds=40, caller_masked='+1 … 0199')
    channel = 'PJSIP/test-00000001'
    line = risk_confirmation({'channel':channel, 'uniqueid':state['uniqueid'], 'caller_masked':state['caller_masked']})
    args={'name':'pbx.channel_hangup','inputs':{'channel':channel,'confirm_risk':line},
          'operator_quotes':{'name':'Hang up','inputs.channel':channel,'inputs.confirm_risk':line}}
    assert verified_quotes('request_action', args, ('Hang up '+channel, line), directory=[])
    assert verified_quotes('request_action', args, ('ok do it',), directory=[]) is None
    proof=card(operations,'pbx.channel_hangup',args['inputs'],native='recent')
    dispatch.decide(admin,admin.external_id,action='confirm',native='recent',proof=proof)
    dispatch.decide(admin,admin.external_id,action='confirm',native='recent',proof=proof)
    sent=[req for req in calls if req['op']=='member_execute']
    assert len(sent)==1 and sent[0]['proof']['risk_ack'] is True


def test_access_or_shape_refusal_has_numbered_operator_steps_and_safe_version(operations, monkeypatch):
    _, admin, _, _, _ = operations
    enable(operations,'pbx.channel_hangup')
    monkeypatch.setattr(member,'_call',lambda *a,**k: ({'ok':False,'error':'unsupported_version','observed_version':'22.0.0'},991,990))
    refusal=member.prepare(admin,member.HangupInput(channel='PJSIP/test-00000001'))
    assert isinstance(refusal,dispatch.Refuse)
    text=str(refusal)
    assert 'Checked on Asterisk 20.20.1; found 22.0.0' in text
    assert all(word in text for word in ['1.','2.','3.','System → Asterisk','Connection Check'])


def test_signed_recent_connected_risk_uses_normal_delivered_card(operations, signed, monkeypatch):
    from pbx_helper.action_evidence import risk_confirmation
    state=operations[-1]
    state.update(state='Up', duration_seconds=40, caller_masked='+1 … 0199')
    channel='PJSIP/test-00000001'
    line=risk_confirmation({'channel':channel,'uniqueid':state['uniqueid'],'caller_masked':state['caller_masked']})
    test_signed_natural_request_and_delivered_native_approval_use_same_bound_intent(
        operations,signed,monkeypatch,'pbx.channel_hangup',
        {'channel':channel,'confirm_risk':line},'Please hang up '+channel+'. '+line)


def test_signed_builder_cannot_take_risk_confirmation_from_its_own_invented_arguments(operations, signed, monkeypatch):
    from .test_actions_model import model
    from pbx_helper.action_evidence import risk_confirmation
    _,admin,_,calls,state=operations
    state.update(state='Up',duration_seconds=40,caller_masked='+1 … 0199')
    enable(operations,'pbx.channel_hangup')
    channel='PJSIP/test-00000001'
    line=risk_confirmation({'channel':channel,'uniqueid':state['uniqueid'],'caller_masked':state['caller_masked']})
    model(monkeypatch,{'name':'pbx.channel_hangup','inputs':{'channel':channel,'confirm_risk':line}})
    result=signed('/internal/chat/message',{**wire(admin),'text':'Please hang up '+channel+'. OK do it.','want_receipt':True}).json()
    assert result.get('card',{}).get('kind') != 'action_review'
    assert not calls


def test_older_connected_card_still_says_connected_and_never_claims_stuck(operations):
    _,admin,_,_,state=operations
    enable(operations,'pbx.channel_hangup')
    state.update(state='Up',duration_seconds=600)
    from pbx_helper.action_evidence import risk_confirmation
    channel='PJSIP/test-00000001'
    assert isinstance(member.prepare(admin,member.HangupInput(channel=channel)),dispatch.Refuse)
    line=risk_confirmation({'channel':channel,'uniqueid':state['uniqueid'],'caller_masked':state['caller_masked']})
    bound=member.prepare(admin,member.HangupInput(channel=channel,confirm_risk=line))
    assert isinstance(bound,member.BoundInput) and bound.proof.risk_ack is True
    fields=dict(member.preview(bound))
    assert fields['State']=='Connected' and fields['Observed duration']=='10 m 0 s'
    assert 'not' in fields['What this proves'] and 'stuck' in fields['What this proves']


def test_long_ringing_then_newly_connected_never_uses_channel_age_to_skip_risk(operations):
    from pbx_helper.action_evidence import risk_confirmation
    _,admin,_,calls,state=operations
    enable(operations,'pbx.channel_hangup')
    state.update(state='Ringing',duration_seconds=21600)
    request=member.HangupInput(channel='PJSIP/test-00000001')
    prior=member.prepare(admin,request)
    assert isinstance(prior,member.BoundInput)
    state.update(state='Up',duration_seconds=21601)
    assert isinstance(member.precheck(admin,prior),dispatch.Refuse)
    refused=member.prepare(admin,request)
    assert isinstance(refused,dispatch.Refuse)
    assert 'time since answer' in str(refused)
    line=risk_confirmation({'channel':request.channel,'uniqueid':state['uniqueid'],'caller_masked':state['caller_masked']})
    approved=member.prepare(admin,member.HangupInput(channel=request.channel,confirm_risk=line))
    assert isinstance(approved,member.BoundInput) and approved.proof.risk_ack
    assert not any(req['op']=='member_execute' for req in calls)
