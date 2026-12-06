"""Exercise the dispatch journal with inert, typed test actions."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from typing import Literal

import pytest
from pydantic import BaseModel, ConfigDict

from services import chat_action_dispatch as dispatch
from services import chat_actions, chat_approval, chat_authority, chat_subscriptions
from .test_authority import site, source


class Inputs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    component: Literal["sample"]


@pytest.fixture
def fixture(site, monkeypatch):
    store, _ = site
    actor = chat_authority.resolve("telegram", "desk", **source())
    events, policy = [], {"enabled": True, "ceiling": 1, "check": None}
    def check(person, inputs):
        return policy["check"]
    def execute(person, inputs):
        events.append(inputs.component)
        if callback := policy.get("callback"):
            callback()
        return "Sample changed."
    action = chat_actions.Action(
        name="fixture.inspect", title="Inspect sample", risk="Changes a sample.",
        request_capability="config.read", approve_capability="config.read", inputs=Inputs,
        default_enabled=True, daily_ceiling=1, preview=lambda inputs: [["Sample", inputs.component]],
        precheck=check, execute=execute,
    )
    monkeypatch.setitem(chat_actions.ACTIONS, action.name, action)
    from services import chat_action_settings
    original_policy = chat_action_settings.policy_in
    def policy_in(db, name):
        if name == action.name:
            return policy["enabled"], policy["ceiling"]
        return original_policy(db, name)
    monkeypatch.setattr(chat_action_settings, "policy_in", policy_in)
    with store.transaction() as db:
        dispatch.create_tables(db)
    return store, actor, action, events, policy


def card(fixture, native="native", room="desk"):
    store, actor, action, _, _ = fixture
    ref = dispatch.issue(actor, room, action.name, Inputs(component="sample"))
    assert ref and dispatch.load(actor, room, ref) == (action, Inputs(component="sample"))
    with store.transaction() as db:
        turn = chat_approval._advance(db, chat_approval._scope(actor, room), actor.link_id, room)
        receipt = f"{len(native)}{native}"
        chat_approval.stage(db, actor, room, receipt, turn, ref)
        chat_approval.displayed(db, actor, room, receipt, native)
    return ref


def press(fixture, ref, native="native", room="desk"):
    return dispatch.decide(fixture[1], room, action="confirm", native=native, proof=ref)


def test_wrong_room_native_version_hash_inputs_rejected(fixture):
    store, actor, _, events, _ = fixture
    ref = card(fixture)
    for candidate in ({**ref, "version": 2}, {**ref, "hash": "0" * 64}):
        assert not press(fixture, candidate)
        assert dispatch.load(actor, "desk", candidate) is None
    assert not press(fixture, ref, room="desk\n1")
    assert not press(fixture, ref, native="other")
    with store.transaction() as db:
        db.execute("UPDATE chat_action_intents SET payload=? WHERE id=?", ('{"component":"other"}', ref["id"]))
    assert dispatch.load(actor, "desk", ref) is None
    assert not press(fixture, ref)
    assert events == []


def test_independent_approvals_compete_for_installation_ceiling(fixture):
    store, _, action, events, _ = fixture
    refs = [(card(fixture, str(i)), str(i)) for i in range(2)]
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda pair: press(fixture, *pair), refs))
    assert sorted("Sample changed." in str(response) for response in results) == [False, True]
    for ref, native in refs:
        press(fixture, ref, native)
    assert events == ["sample"]
    with store.transaction() as db:
        assert dispatch.usage_in(db, action.name) == 1


def test_deferred_precheck_reports_final_result_through_signed_delivery_protocol(fixture, monkeypatch):
    store, _, _, events, policy = fixture
    now = [1_800_000_000]
    monkeypatch.setattr(dispatch, "_now", lambda: now[0])
    policy["check"] = dispatch.Defer("The sample is busy.")
    ref = card(fixture)
    initial = press(fixture, ref)
    assert "busy" in str(initial) and "minutes" in str(initial)
    assert not events
    policy["check"] = None
    now[0] += dispatch.RETRY_SECONDS
    dispatch.recover()
    dispatch.recover()
    assert events == ["sample"]
    exchange = lambda **cmd: asyncio.run(chat_subscriptions.exchange({"channel":"telegram", **source(), **cmd}))
    handles = [item["handle"] for item in exchange(op="list")["items"]]
    assert ref["id"] in handles
    claim = exchange(op="claim", handle=ref["id"])
    message = exchange(op="attempt", receipt=claim["receipt"])
    assert message["destination"] == "desk"
    assert message["card"]["kind"] == "action_result" and "Sample changed." in str(message)
    assert exchange(op="finish", receipt=claim["receipt"], outcome="sent") == {"state":"sent"}
    assert ref["id"] not in [item["handle"] for item in exchange(op="list")["items"]]


def test_deferred_expiry_and_new_master_state(fixture, monkeypatch):
    _, _, _, events, policy = fixture
    now = [1_800_000_000]
    monkeypatch.setattr(dispatch, "_now", lambda: now[0])
    policy["check"] = dispatch.Defer("Waiting.")
    first = card(fixture)
    press(fixture, first)
    now[0] += dispatch.WAIT_SECONDS + 1
    policy["check"] = None
    dispatch.recover()
    assert "expired" in str(press(fixture, first)).lower()
    second = card(fixture, "two")
    original = dispatch._dispatch
    def flip_before_dispatch(item):
        policy["enabled"] = False
        return original(item)
    monkeypatch.setattr(dispatch, "_dispatch", flip_before_dispatch)
    assert "turned off" in str(press(fixture, second, "two")).lower()
    assert events == []


def test_interrupted_effect_has_durable_unknown_and_home_without_reexecution(fixture):
    from services import alerts
    _, _, _, events, policy = fixture
    def stop():
        raise KeyboardInterrupt
    policy["callback"] = stop
    ref = card(fixture)
    with pytest.raises(KeyboardInterrupt):
        press(fixture, ref)
    dispatch.recover()
    dispatch.recover()
    result = press(fixture, ref)
    assert "cannot confirm" in str(result)
    with alerts._db() as db:
        rows = db.execute("SELECT detail FROM alerts WHERE kind='chat_action_unknown'").fetchall()
    assert len(rows) == 1 and "cannot confirm" in rows[0][0]
    assert events == ["sample"]


def test_recovery_during_live_execution_cannot_reclassify_or_duplicate_it(fixture):
    _, _, _, events, policy = fixture
    started, resume = Event(), Event()
    def pause():
        started.set()
        assert resume.wait(3)
    policy["callback"] = pause
    ref = card(fixture)
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(press, fixture, ref)
        try:
            assert started.wait(3)
            dispatch.recover()
        finally:
            resume.set()
        assert "Sample changed." in str(pending.result())
    assert events == ["sample"]


def test_precondition_changes_between_reservation_and_dispatch(fixture, monkeypatch):
    store, _, action, events, policy = fixture
    now = [1_800_000_000]
    monkeypatch.setattr(dispatch, "_now", lambda: now[0])
    ref = card(fixture)
    original = dispatch._dispatch
    def become_busy(ident):
        policy["check"] = dispatch.Defer("A new call started.")
        return original(ident)
    monkeypatch.setattr(dispatch, "_dispatch", become_busy)
    assert "new call" in str(press(fixture, ref))
    assert not events
    with store.transaction() as db:
        assert dispatch.usage_in(db, action.name) == 0
    policy["check"] = None
    monkeypatch.setattr(dispatch, "_dispatch", original)
    now[0] += dispatch.RETRY_SECONDS
    dispatch.recover()
    dispatch.recover()
    assert events == ["sample"]
    with store.transaction() as db:
        assert dispatch.usage_in(db, action.name) == 1


def test_success_journals_metadata_and_public_home_once_even_when_alert_store_is_down(fixture, monkeypatch):
    from services import alerts
    store, _, _, events, _ = fixture
    ref = card(fixture)
    assert "Sample changed." in str(press(fixture, ref))
    actual_db = alerts._db
    def offline():
        raise OSError()
    monkeypatch.setattr(alerts, "_db", offline)
    dispatch.recover()
    monkeypatch.setattr(alerts, "_db", actual_db)
    dispatch.recover()
    dispatch.recover()
    with actual_db() as db:
        reports = [alerts._public(r, True) for r in db.execute("SELECT * FROM alerts WHERE kind='chat_action_completed'")]
    assert len(reports) == 1 and "Inspect sample" in reports[0]["detail"] and "Sample changed." not in reports[0]["detail"]
    with store.transaction() as db:
        rows = db.execute("SELECT result,message_text FROM assistant_actions WHERE kind='dispatch'").fetchall()
    assert [tuple(row) for row in rows] == [("completed", None)]
    assert events == ["sample"]


def test_deferral_stops_after_bounded_attempts_even_before_deadline(fixture, monkeypatch):
    _, _, _, events, policy = fixture
    now = [1_800_000_000]
    monkeypatch.setattr(dispatch, "_now", lambda: now[0])
    monkeypatch.setattr(dispatch, "MAX_PRECHECKS", 2)
    policy["check"] = dispatch.Defer("The sample is busy.")
    ref = card(fixture)
    press(fixture, ref)
    for _ in range(2):
        now[0] += dispatch.RETRY_SECONDS
        dispatch.recover()
    assert "expired" in str(press(fixture, ref)).lower()
    assert not events


def test_changed_authority_drops_deferred_result_before_native_attempt(fixture, monkeypatch):
    store, actor, _, events, policy = fixture
    now = [1_800_000_000]
    monkeypatch.setattr(dispatch, "_now", lambda: now[0])
    ref = card(fixture)
    policy["check"] = dispatch.Defer("Waiting.")
    press(fixture, ref)
    now[0] += dispatch.RETRY_SECONDS
    policy["check"] = None
    dispatch.recover()
    exchange = lambda **cmd: asyncio.run(chat_subscriptions.exchange({"channel":"telegram", **source(), **cmd}))
    receipt = exchange(op="claim", handle=ref["id"])["receipt"]
    from services import chat_links
    chat_links.remove_link(actor.link_id)
    assert exchange(op="attempt", receipt=receipt) == {"state":"held"}
    assert ref["id"] not in str(exchange(op="list"))
    assert events == ["sample"]


def test_definition_upgrade_with_original_proof_refuses_effect(fixture, monkeypatch):
    from dataclasses import replace
    _, actor, entry, events, _ = fixture
    ref = card(fixture)
    monkeypatch.setitem(chat_actions.ACTIONS, entry.name, replace(entry, version=2))
    assert dispatch.load(actor, "desk", ref) is None
    assert press(fixture, ref) is None
    assert events == []


def test_model_cannot_issue_for_an_unlinked_room_or_wrong_input_shape(fixture):
    _, actor, entry, _, _ = fixture
    assert dispatch.issue(actor, "other", entry.name, Inputs(component="sample")) is None
    assert dispatch.issue(actor, "desk", entry.name, {"component":"sample", "other":True}) is None


def test_late_acknowledgement_never_reopens_attempted_result(fixture, monkeypatch):
    _, _, _, events, policy = fixture
    now = [1_800_000_000]
    monkeypatch.setattr(dispatch, "_now", lambda: now[0])
    ref = card(fixture)
    policy["check"] = dispatch.Defer("Waiting.")
    press(fixture, ref)
    now[0] += dispatch.RETRY_SECONDS
    policy["check"] = None
    dispatch.recover()
    exchange = lambda **cmd: asyncio.run(chat_subscriptions.exchange({"channel":"telegram", **source(), **cmd}))
    receipt = exchange(op="claim", handle=ref["id"])["receipt"]
    exchange(op="attempt", receipt=receipt)
    # A lost native acknowledgement cannot be assumed to mean the message was lost.
    now[0] += 61
    assert ref["id"] not in str(exchange(op="list"))
    monkeypatch.setattr(chat_subscriptions, "_delivery_mode", lambda *a: None)
    with pytest.raises(chat_subscriptions.Conflict):
        exchange(op="claim", handle=ref["id"])
    now[0] += 61
    assert ref["id"] not in str(exchange(op="list"))
    assert events == ["sample"]
