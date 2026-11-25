from dataclasses import replace

from .test_apply import delivered, draft, people


def test_registry_offers_only_current_linked_direct_admin(people):
    from services import chat_actions

    store, (owner, _, viewer) = people
    assert [a.name for a in chat_actions.offered(owner)] == ["proposal.apply"]
    principals = (None, viewer, owner.on_behalf_of,
                  replace(owner, audience="counts", group_id="crew"),
                  replace(owner, generation=owner.generation+1),
                  replace(owner, id="assistant"), replace(owner, link_id="another-link"))
    for person in principals:
        assert not chat_actions.offered(person)
    with store.transaction() as db:
        db.execute("UPDATE accounts SET disabled=1 WHERE id=?", (owner.on_behalf_of.id,))
    assert not chat_actions.offered(owner)


def test_request_is_read_only_and_does_not_grant_old_or_foreign_proposals(draft, people):
    from assistant import proposals
    from services import chat_actions

    _, person, ref = draft
    _, (_, other, _) = people
    inputs = {"id": ref["id"]}
    assert chat_actions.request(person, person.external_id, "proposal.apply", inputs)
    assert proposals.get(ref["id"])["state"] == "pending"
    assert not chat_actions.request(other, other.external_id, "proposal.apply", inputs)
    assert not chat_actions.request(person, person.external_id, "proposal.undo", inputs)
    for name, value in (("unknown", inputs), ("proposal.apply", {**inputs, "extra": True}),
                        ("proposal.apply", {"id": 1}), ("proposal.apply", None)):
        assert not chat_actions.request(person, person.external_id, name, value)


def test_undo_tool_points_only_to_existing_own_native_card_without_extending_ttl(draft):
    from services import chat_actions, chat_approval

    store, person, apply = draft
    delivered(store, person, apply, "a1")
    written = chat_approval.decide(person, person.external_id, action="apply", native="a1", proof=apply)
    undo = {**apply, "action": "undo", "version": written["revision"]}
    delivered(store, person, undo, "u1")
    assert "proposal.undo" in {a.name for a in chat_actions.offered(person)}
    card, proof = chat_actions.request(person, person.external_id, "proposal.undo", {"id":apply["id"]})
    assert proof is None and "original" in card["text"]
    assert not chat_actions.request(person, "other-room", "proposal.undo", {"id":apply["id"]})
    with store.transaction() as db:
        chat_approval.advance_outbound(db, person.link_id)
    # A new feed message closes the bare-reply window, but a quoted native card stays valid.
    assert chat_actions.request(person, person.external_id, "proposal.undo", {"id":apply["id"]})
    with store.transaction() as db:
        db.execute("UPDATE chat_decision_cards SET expires=0 WHERE action='undo'")
    assert not chat_actions.request(person, person.external_id, "proposal.undo", {"id":apply["id"]})

def test_request_and_approval_grants_are_independent_and_approval_needs_linked_admin(people, monkeypatch):
    from services import chat_actions

    store, (admin, _, viewer) = people
    sample = replace(chat_actions.ACTIONS["proposal.apply"], name="fixture.preview",
                     request_capability="calls.read", approve_capability="calls.read")
    monkeypatch.setitem(chat_actions.ACTIONS, sample.name, sample)
    with store.transaction() as db:
        assert chat_actions.permitted_in(db, viewer, sample)
        assert not chat_actions.permitted_in(db, viewer, sample, approve=True)
        assert chat_actions.permitted_in(db, admin, sample, approve=True)


def test_installation_master_blocks_existing_result_card_and_keeps_web_undo(draft):
    from services import chat_actions, chat_action_settings, chat_approval
    from services.config_undo import undo_revision
    from services.revisions import Actor
    from agents_store import AgentsStore

    store, person, apply = draft
    delivered(store, person, apply, "result-apply")
    result = chat_approval.decide(person, person.external_id, action="apply", native="result-apply", proof=apply)
    undo = {**apply, "action":"undo", "version":result["revision"]}
    delivered(store, person, undo, "result-undo")
    actor = person.on_behalf_of
    chat_action_settings.configure_master(False, expected=1, actor=actor)
    assert not chat_actions.offered(person, person.external_id)
    assert not chat_approval.decide(person, person.external_id, action="undo", native="result-undo", proof=undo)
    with AgentsStore() as agents:
        assert agents.get_by_slug("desk")["greeting"] == "Hello"
    assert undo_revision(undo["version"], Actor(actor.name, "user", actor.id)).ok
    with AgentsStore() as agents:
        assert agents.get_by_slug("desk")["greeting"] == "Welcome"


def test_service_and_agent_controls_require_explicit_enablement_and_current_admin(people):
    from services import chat_actions, chat_action_settings

    store, (admin, _, viewer) = people
    operations = {"service.restart", "agent.set_enabled", "agent.set_default",
                  "engine.switch", "engine.switch_back"}
    for name in sorted(operations):
        action = chat_actions.ACTIONS[name]
        assert not action.default_enabled and action.daily_ceiling > 0
        with store.transaction() as db:
            assert not chat_actions.permitted_in(db, admin, action, approve=True)
        chat_action_settings.configure_action(name, True, expected=1, actor=admin.on_behalf_of)
        with store.transaction() as db:
            assert chat_actions.permitted_in(db, admin, action, approve=True)
            for principal in (viewer, None, admin.on_behalf_of, replace(admin, audience="counts", group_id="crew"),
                              replace(admin, generation=admin.generation + 1), replace(admin, link_id="old")):
                assert not chat_actions.permitted_in(db, principal, action, approve=True)
    chat_action_settings.configure_master(False, expected=1, actor=admin.on_behalf_of)
    assert not chat_actions.offered(admin, admin.external_id)
