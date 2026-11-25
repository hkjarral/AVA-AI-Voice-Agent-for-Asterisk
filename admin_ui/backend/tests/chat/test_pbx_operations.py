"""Native signed approval uses invented PBX helper observations only."""

from unittest.mock import AsyncMock
import pytest
from .test_apply import people, signed, wire, acknowledge
from .test_actions_model import model
from services import chat_pbx_operations as operations
from services import chat_actions, chat_action_dispatch as dispatch

SNAP = {
    "schema_version": 1,
    "instance": "a" * 64,
    "config_proof": "b" * 64,
    "target_proof": None,
    "idle": True,
    "module_running": None,
    "endpoint_available": None,
}


@pytest.fixture
def runtime(monkeypatch):
    requests = []
    state = dict(SNAP)

    async def helper(request, **kwargs):
        requests.append((request, kwargs))
        if request["op"] == "probe_socket":
            return {
                "ok": True,
                "result": {"socket_uid": 995, "socket_gid": 995, "socket_mode": 432},
            }
        if request["op"].endswith("_inspect"):
            return {"ok": True, "result": dict(state)}
        if request["op"].endswith("_execute"):
            return {
                "ok": True,
                "result": {
                    "dispatch": "sent",
                    "acceptance": "unknown",
                    "postcondition": "unknown",
                    "current": dict(state),
                    "reason": None,
                },
            }
        pytest.fail("arbitrary helper operation")

    from services import pbx_launcher, pbx_detect

    monkeypatch.setattr(pbx_launcher, "writer_barrier", AsyncMock())
    monkeypatch.setattr(pbx_launcher, "run_helper", helper)
    monkeypatch.setattr(pbx_detect, "_local_ari_host", lambda: True)
    return requests, state


def test_actions_disabled_default_strict_public_inputs_and_private_admin_scope(
    people, runtime
):
    _, (person, _, viewer) = people
    actions = operations.actions()
    assert set(actions) == {
        "pbx.reload_dialplan",
        "pbx.reload_pjsip",
        "pbx.qualify_endpoint",
    }
    assert all(not action.default_enabled for action in actions.values())
    with pytest.raises(ValueError):
        actions["pbx.reload_dialplan"].inputs.model_validate(
            {"command": "core stop now"}
        )
    with pytest.raises(ValueError):
        actions["pbx.qualify_endpoint"].inputs.model_validate(
            {"endpoint": "desk;core stop now"}
        )
    assert (
        operations.prepare(
            "dialplan_reload", viewer, operations.ReloadInput()
        ).__class__
        is dispatch.Refuse
    )
    assert runtime[0] == []


def test_prepare_read_only_binding_changed_pending_config_refuses(people, runtime):
    _, (person, _, _) = people
    requests, state = runtime
    bound = operations.prepare("dialplan_reload", person, operations.ReloadInput())
    assert isinstance(bound, operations.BoundOperation)
    assert all(
        r[0]["op"].endswith("_inspect") or r[0]["op"] == "probe_socket"
        for r in requests
    )
    assert all(r[1]["read_only"] is True for r in requests)
    assert "already saved" in str(operations.preview(bound)).lower()
    assert "FreePBX GUI edits awaiting Apply Config" in str(operations.preview(bound))
    state["config_proof"] = "c" * 64
    assert isinstance(operations.precheck(person, bound), dispatch.Refuse)
    assert not any(r[0]["op"].endswith("_execute") for r in requests)


def test_public_arguments_or_unapproved_bound_cannot_execute(people, runtime):
    _, (person, _, _) = people
    assert isinstance(
        operations.execute(person, operations.ReloadInput()), dispatch.Refuse
    )
    bound = operations.prepare("dialplan_reload", person, operations.ReloadInput())
    assert isinstance(operations.execute(person, bound), dispatch.Refuse)
    assert not any(r[0]["op"].endswith("_execute") for r in runtime[0])


@pytest.mark.parametrize(
    "kind", ["dialplan_reload", "pjsip_reload", "endpoint_qualify"]
)
def test_signed_card_delivered_approved_once_then_unknown_result(
    people, signed, monkeypatch, runtime, kind
):
    store, (person, _, _) = people
    requests, state = runtime
    if kind == "pjsip_reload":
        state["module_running"] = True
    if kind == "endpoint_qualify":
        state.update(config_proof=None, target_proof="d" * 64, endpoint_available=True)
    action = operations.actions()[operations.NAMES[kind]]
    monkeypatch.setitem(chat_actions.ACTIONS, action.name, action)
    with store.transaction() as db:
        db.execute("INSERT INTO chat_action_switches VALUES(?,1,2)", (action.name,))
    inputs = {"endpoint": "desk-01"} if kind == "endpoint_qualify" else {}
    model(monkeypatch, {"name": action.name, "inputs": inputs})
    identity = wire(person)
    payload = {
        **identity,
        "text": (
            "Qualify desk-01"
            if kind == "endpoint_qualify"
            else "Reload PJSIP" if kind == "pjsip_reload" else "Reload the dialplan"
        ),
        "want_receipt": True,
    }
    card = signed("/internal/chat/message", payload).json()
    if card.get("kind") == "text" and "stored" in card.get("text", ""):
        acknowledge(signed, identity, card)
        card = signed("/internal/chat/message", payload).json()
    assert card.get("card", {}).get("kind") == "action_review", card
    if kind == "endpoint_qualify":
        assert "sends a test request to the phone" in str(card["card"]).lower()
    assert not any(r[0]["op"].endswith("_execute") for r in requests)
    for kind in ("check_delivery", "delivered"):
        assert signed(
            "/internal/chat/message",
            {**identity, "kind": kind, "receipt": card["receipt"], "native_ref": "701"},
        ).json()["accepted"]
    decision = {**identity, "native": "701", "action": "confirm"}
    response = signed("/internal/chat/proposal-decision", decision).json()
    signed("/internal/chat/proposal-decision", decision)
    assert len([r for r in requests if r[0]["op"].endswith("_execute")]) == 1
    with store.transaction() as db:
        row = db.execute(
            "SELECT id,state FROM chat_action_intents WHERE name=?", (action.name,)
        ).fetchone()
    with store.transaction() as db:
        db.execute(
            "UPDATE chat_action_intents SET next_check=0 WHERE id=?", (row["id"],)
        )
    dispatch._dispatch(row["id"])
    with store.transaction() as db:
        row = db.execute(
            "SELECT state,result FROM chat_action_intents WHERE id=?", (row["id"],)
        ).fetchone()
    assert row["state"] == "unknown" and "not confirmed" in row["result"].lower()
    assert len([r for r in requests if r[0]["op"].endswith("_execute")]) == 1


def test_empty_and_nonempty_action_name_quotes_are_typed_operator_evidence_only():
    from assistant.draft_grounding import verified_quotes

    words = ("Reload the dialplan",)
    request = {
        "name": "pbx.reload_dialplan",
        "inputs": {},
        "operator_quotes": {"name": words[0]},
    }
    assert verified_quotes("request_action", request, words, directory=[]) == {
        "name": words[0]
    }
    assert (
        verified_quotes(
            "request_action", request, ("Read the current status",), directory=[]
        )
        is None
    )
    assert (
        verified_quotes(
            "request_action", {**request, "operator_quotes": {}}, words, directory=[]
        )
        is None
    )
    named = {
        "name": "pbx.qualify_endpoint",
        "inputs": {"endpoint": "desk-01"},
        "operator_quotes": {"name": "Qualify", "inputs.endpoint": "desk-01"},
    }
    assert (
        verified_quotes("request_action", named, ("Qualify desk-01",), directory=[])
        == named["operator_quotes"]
    )
    assert (
        verified_quotes(
            "request_action",
            {**named, "operator_quotes": {"name": "Qualify"}},
            ("Qualify desk-01",),
            directory=[],
        )
        is None
    )
    assert (
        verified_quotes("request_action", named, ("Qualify desk-02",), directory=[])
        is None
    )


def test_groups_and_counts_only_identity_cannot_receive_endpoint_review(
    people, runtime
):
    from dataclasses import replace

    _, (person, _, viewer) = people
    action = operations.actions()["pbx.qualify_endpoint"]
    for actor in (
        viewer,
        replace(person, group_id="private-fictional-group", audience="group_counts"),
    ):
        result = operations.prepare(
            "endpoint_qualify", actor, operations.QualifyInput(endpoint="desk-01")
        )
        assert isinstance(result, dispatch.Refuse) and "desk-01" not in result.text
    assert runtime[0] == []


def test_dispatch_effect_claim_survives_concurrent_workers_and_restart(people):
    from concurrent.futures import ThreadPoolExecutor

    store, _ = people
    with ThreadPoolExecutor(4) as pool:
        claims = list(pool.map(lambda _: operations._claim("e" * 32), range(4)))
    assert claims.count(True) == 1
    assert operations._claim("e" * 32) is False
    import subprocess, sys

    script = "from services.chat_pbx_operations import _claim; assert _claim('e'*32) is False"
    restarted = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, timeout=8
    )
    assert restarted.returncode == 0, restarted.stderr.decode()


def test_read_response_cannot_supply_new_operation_or_force_execution(
    people, runtime, monkeypatch
):
    _, (person, _, _) = people
    from services import pbx_launcher

    async def injected(*args, **kwargs):
        return {
            "ok": True,
            "result": {
                **SNAP,
                "op": "core stop now",
                "command": "module unload res_pjsip.so",
            },
        }

    monkeypatch.setattr(pbx_launcher, "run_helper", injected)
    assert isinstance(
        operations.prepare("dialplan_reload", person, operations.ReloadInput()),
        dispatch.Refuse,
    )
    assert not any(r[0]["op"].endswith("_execute") for r in runtime[0])


@pytest.mark.parametrize(
    "intervention", ["revoke", "disable", "pending_edit", "writer_unknown"]
)
def test_current_authority_and_changed_safety_gates_stop_after_review(
    people, signed, monkeypatch, runtime, intervention
):
    store, (person, _, _) = people
    requests, state = runtime
    action = operations.actions()["pbx.reload_dialplan"]
    monkeypatch.setitem(chat_actions.ACTIONS, action.name, action)
    with store.transaction() as db:
        db.execute("INSERT INTO chat_action_switches VALUES(?,1,2)", (action.name,))
    model(monkeypatch, {"name": action.name, "inputs": {}})
    identity = wire(person)
    payload = {**identity, "text": "Reload the dialplan", "want_receipt": True}
    card = signed("/internal/chat/message", payload).json()
    if card.get("kind") == "text" and "stored" in card.get("text", ""):
        acknowledge(signed, identity, card)
        card = signed("/internal/chat/message", payload).json()
    assert card.get("card", {}).get("kind") == "action_review"
    for kind in ("check_delivery", "delivered"):
        assert signed(
            "/internal/chat/message",
            {**identity, "kind": kind, "receipt": card["receipt"], "native_ref": "719"},
        ).json()["accepted"]
    if intervention == "revoke":
        store.update(person.on_behalf_of.id, role="viewer")
    if intervention == "disable":
        with store.transaction() as db:
            db.execute(
                "UPDATE chat_action_switches SET enabled=0 WHERE name=?", (action.name,)
            )
    if intervention == "pending_edit":
        state["config_proof"] = "f" * 64
    if intervention == "writer_unknown":
        from services import pbx_launcher

        monkeypatch.setattr(
            pbx_launcher,
            "writer_barrier",
            AsyncMock(side_effect=RuntimeError("synthetic fence")),
        )
    signed(
        "/internal/chat/proposal-decision",
        {**identity, "native": "719", "action": "confirm"},
    )
    dispatch.recover()
    assert not any(r[0]["op"].endswith("_execute") for r in requests)


def test_endpoint_id_quote_must_match_case_sensitive_identifier_not_an_alias():
    from assistant.draft_grounding import verified_quotes

    request = {
        "name": "pbx.qualify_endpoint",
        "inputs": {"endpoint": "desk-01"},
        "operator_quotes": {"name": "Qualify", "inputs.endpoint": "DESK-01"},
    }
    assert (
        verified_quotes("request_action", request, ("Qualify DESK-01",), directory=[])
        is None
    )


def test_ambiguous_helper_refusal_cannot_become_nothing_sent_claim():
    with pytest.raises(ValueError):
        operations.Result.model_validate(
            {
                "dispatch": "refused",
                "acceptance": "unknown",
                "postcondition": "unknown",
                "current": None,
                "reason": "unavailable",
            }
        )
