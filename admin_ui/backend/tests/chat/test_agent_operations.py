"""Agent chat operations bind the complete state and use the audited writer."""
import pytest

from agents_store import AgentsStore
from services.chat_action_dispatch import Refuse
from services.revisions import RevisionStore
from services.admin_state_migration import journal_path
from .test_apply import people, signed


@pytest.fixture
def agents(people, monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTS_DB_PATH", str(tmp_path / "agents.db"))
    with AgentsStore() as db:
        db.create(display_name="Reception", slug="reception", provider="local", prompt="Help", greeting="Hi")
        db.create(display_name="Sales", slug="sales", provider="local", prompt="Sell", greeting="Hello")
        db.create(display_name="Paused", slug="paused", provider="local", prompt="Help", is_active=0)
    return people[1][0]


def prepare(person, name, **inputs):
    from services.chat_agent_operations import actions
    action = actions()[name]
    return action, action.prepare(person, action.inputs.model_validate(inputs))


def test_disable_default_previews_promotion_then_audits_group(agents):
    action, bound = prepare(agents, "agent.set_enabled", slug="reception", enabled=False)
    assert not isinstance(bound, Refuse) and not action.default_enabled
    text = str(action.preview(bound))
    assert "Reception" in text and "Sales" in text and "default" in text.lower()
    assert action.precheck(agents, bound) is None
    assert "disabled" in action.execute(agents, bound).lower()
    with AgentsStore() as db:
        assert not db.get_by_slug("reception")["is_active"]
        assert db.get_default()["slug"] == "sales"
    history = RevisionStore(journal_path())
    old, new = (history.last_committed("agent:" + slug) for slug in ("reception", "sales"))
    assert old.group_id and old.group_id == new.group_id
    assert old.approved_by == agents.on_behalf_of.id and old.actor_principal_id == agents.on_behalf_of.id
    assert isinstance(action.precheck(agents, bound), Refuse)


def test_make_default_uses_real_writer_and_rejects_inactive(agents):
    action, bound = prepare(agents, "agent.set_default", slug="sales")
    assert not isinstance(bound, Refuse)
    assert "Reception" in str(action.preview(bound)) and "Sales" in str(action.preview(bound))
    assert "default" in action.execute(agents, bound).lower()
    with AgentsStore() as db:
        assert db.get_default()["slug"] == "sales"
    assert isinstance(prepare(agents,"agent.set_default",slug="paused")[1], Refuse)


@pytest.mark.parametrize("change", ["rename", "delete_recreate", "promotion", "unrelated_state"])
def test_stale_bound_state_refuses_without_mutation(agents, change):
    action, bound = prepare(agents,"agent.set_enabled",slug="reception",enabled=False)
    with AgentsStore() as db:
        if change == "rename":
            db.update("reception", display_name="Other")
        elif change == "delete_recreate":
            db.delete("reception")
            db.create(display_name="Reception",slug="reception",provider="local",prompt="Help")
        elif change == "promotion":
            db.set_active("sales", False)
        else:
            db.update("paused", greeting="Changed")
    assert isinstance(action.precheck(agents,bound), Refuse)
    assert "changed" in action.execute(agents,bound).text.lower()
    with AgentsStore() as db:
        assert db.get_by_slug("reception")["is_active"]


def test_writer_rechecks_staleness_at_mutation_boundary(agents, monkeypatch):
    from services import agent_writes
    action, bound = prepare(agents,"agent.set_enabled",slug="reception",enabled=False)
    original = agent_writes.store_operation
    def race(store,*args,**kwargs):
        store.conn.execute("UPDATE agents SET greeting='Raced' WHERE slug='reception'")
        store.conn.commit()
        return original(store,*args,**kwargs)
    monkeypatch.setattr(agent_writes,"store_operation",race)
    assert "changed" in action.execute(agents,bound).text.lower()
    with AgentsStore() as db:
        assert db.get_by_slug("reception")["is_active"]


def test_silent_writer_noop_is_rolled_back_and_not_reported_as_success(agents, monkeypatch):
    action, bound = prepare(agents,"agent.set_default",slug="sales")
    monkeypatch.setattr(AgentsStore,"_set_default",lambda *args:None)
    assert "not" in action.execute(agents,bound).text.lower()
    with AgentsStore() as db:
        assert db.get_default()["slug"] == "reception"


def test_last_active_disable_warns_about_no_active_default(agents):
    with AgentsStore() as db:
        db.set_active("sales",False)
    action,bound=prepare(agents,"agent.set_enabled",slug="reception",enabled=False)
    assert "no active" in str(action.preview(bound)).lower()
    action.execute(agents,bound)
    with AgentsStore() as db:
        assert db.get_default() is None


def test_viewer_and_missing_target_are_refused(agents, people):
    assert isinstance(prepare(people[1][2],"agent.set_enabled",slug="reception",enabled=False)[1],Refuse)
    assert isinstance(prepare(agents,"agent.set_default",slug="missing")[1],Refuse)


@pytest.mark.parametrize("words,enabled,accepted", [
    ("Can we stop the reception agent for now",False,True),
    ("Please turn Reception off",False,True),
    ("Resume the Reception agent",True,True),
    ("Enable Reception",True,True),
    ("Stop Reception",True,False),
    ("Enable Reception",False,False),
    ("ok do it",False,False),
    ("Do not stop Reception",False,False),
    ("Stop letting callers interrupt Reception",False,False),
    ("Shorten the Reception greeting",False,False),
    ("Disable Sales",False,False),
])
def test_named_agent_activation_has_its_own_human_intent(agents,monkeypatch,words,enabled,accepted):
    from services import chat_actions
    from services.chat_agent_operations import actions
    from assistant.draft_grounding import grounded
    for name,action in actions().items():
        monkeypatch.setitem(chat_actions.ACTIONS,name,action)
    args={"name":"agent.set_enabled","inputs":{"slug":"reception","enabled":enabled},"operator_evidence":words}
    if accepted:
        from assistant.draft_directory import read
        from admin_ui.backend.tests.assistant.draft_quote_fixtures import quotations
        args["operator_quotes"]=quotations("request_action",args,(words,),read((words,)))
    assert grounded("request_action",args,(words,)) is accepted


@pytest.mark.parametrize("words,accepted", [("Make Reception the default agent",True),
    ("Use Reception as default",True), ("Reception",False), ("ok do it",False),
    ("Don't make Reception the default",False), ("Make Sales default",False),
    ("What is the default for Reception",False)])
def test_named_default_selection_needs_change_intent(agents,monkeypatch,words,accepted):
    from services import chat_actions
    from services.chat_agent_operations import actions
    from assistant.draft_grounding import grounded
    for name,action in actions().items():
        monkeypatch.setitem(chat_actions.ACTIONS,name,action)
    args={"name":"agent.set_default","inputs":{"slug":"reception"}}
    if accepted:
        args["operator_quotes"]={"name":words,"inputs.slug":"Reception"}
    assert grounded("request_action",args,(words,)) is accepted


def test_agent_group_writer_rolls_back_failed_postcondition_and_undoes_together(agents):
    from services.agent_writes import update_agents_group, ProposalTargetChanged
    from services.config_actor import actor_from_principal
    from services.config_undo import undo_revision
    options=dict(actor=actor_from_principal(agents.on_behalf_of),summary="Fixture routing",group_id="f"*32,
                 approved_by=agents.on_behalf_of.id)
    updates={"reception":{"provider":"backup"},"sales":{"provider":"backup"}}
    with pytest.raises(ProposalTargetChanged):
        update_agents_group(updates,postcondition=lambda:False,**options)
    with AgentsStore() as db:
        assert db.get_by_slug("reception")["provider"] == db.get_by_slug("sales")["provider"] == "local"
    revisions=update_agents_group(updates,**options)
    assert revisions.keys() == {"agent:reception","agent:sales"}
    assert undo_revision(revisions["agent:reception"],options["actor"]).ok
    with AgentsStore() as db:
        assert db.get_by_slug("reception")["provider"] == db.get_by_slug("sales")["provider"] == "local"


def test_raced_execute_is_durably_refused_without_home_success(agents, people, monkeypatch):
    from services import agent_writes, chat_actions, chat_action_dispatch as dispatch
    from services.chat_agent_operations import actions
    from .test_apply import delivered
    action=actions()["agent.set_enabled"]
    monkeypatch.setitem(chat_actions.ACTIONS,action.name,action)
    store=people[0]
    with store.transaction() as db:
        db.execute("INSERT OR REPLACE INTO chat_action_switches VALUES(?,1,1)",(action.name,))
    offer=chat_actions.request(agents,agents.external_id,action.name,{"slug":"reception","enabled":False})
    assert offer and offer[1]
    proof=offer[1]
    delivered(store,agents,proof,"native-agent")
    original=agent_writes.store_operation
    def race(agent_store,*args,**kwargs):
        agent_store.conn.execute("UPDATE agents SET greeting='Raced' WHERE slug='reception'")
        agent_store.conn.commit()
        return original(agent_store,*args,**kwargs)
    monkeypatch.setattr(agent_writes,"store_operation",race)
    result=dispatch.decide(agents,agents.external_id,action="confirm",native="native-agent",proof=proof)
    assert "Nothing was changed" in str(result)
    with store.transaction() as db:
        row=db.execute("SELECT state,home_pending FROM chat_action_intents WHERE id=?",(proof["id"],)).fetchone()
        assert tuple(row) == ("refused",0)
        assert db.execute("SELECT count(*) FROM assistant_actions WHERE kind='dispatch'").fetchone()[0] == 0
    with AgentsStore() as db:
        assert db.get_by_slug("reception")["is_active"]


def test_signed_natural_agent_request_is_card_only_until_native_approval(agents, people, signed, monkeypatch):
    from services import chat_actions
    from services.chat_agent_operations import actions
    from .test_actions_model import model
    from .test_apply import wire
    action=actions()["agent.set_enabled"]
    monkeypatch.setitem(chat_actions.ACTIONS,action.name,action)
    with people[0].transaction() as db:
        db.execute("INSERT OR REPLACE INTO chat_action_switches VALUES(?,1,1)",(action.name,))
    words="Can we stop the reception agent for now"
    wires=model(monkeypatch,{"name":action.name,"inputs":{"slug":"reception","enabled":False},"operator_evidence":words})
    identity=wire(agents)
    response=signed("/internal/chat/message",{**identity,"text":words,"want_receipt":True}).json()
    assert response["card"]["kind"] == "action_review" and len(wires) == 2
    assert "Sales" in str(response["card"]["fields"])
    with AgentsStore() as db:
        assert db.get_by_slug("reception")["is_active"]
    for kind in ("check_delivery","delivered"):
        assert signed("/internal/chat/message",{**identity,"kind":kind,"receipt":response["receipt"],
                                                **({"native_ref":"agent-native"} if kind == "delivered" else {})}).json()["accepted"]
    decision={**identity,"action":"confirm","native":"agent-native"}
    result=signed("/internal/chat/proposal-decision",decision).json()
    assert "disabled" in str(result)
    replay=signed("/internal/chat/proposal-decision",decision).json()
    assert "disabled" in str(replay)
    with AgentsStore() as db:
        assert not db.get_by_slug("reception")["is_active"] and db.get_default()["slug"] == "sales"
    with people[0].transaction() as db:
        assert db.execute("SELECT count(*) FROM chat_action_intents WHERE state='done'").fetchone()[0] == 1


@pytest.mark.parametrize("words",["Disable Reception then enable Reception", "Disable Reception. Actually don't disable Reception"])
def test_conflicting_or_cancelled_agent_intent_cannot_issue_card(agents,monkeypatch,words):
    from services import chat_actions
    from services.chat_agent_operations import actions
    from assistant.draft_grounding import grounded
    monkeypatch.setitem(chat_actions.ACTIONS,"agent.set_enabled",actions()["agent.set_enabled"])
    assert not grounded("request_action",{"name":"agent.set_enabled","inputs":{"slug":"reception","enabled":False},
                                         "operator_evidence":words},(words,))

def test_default_refusal_explains_each_recovery_step(agents):
    for slug, expected in [("missing", "choose an existing agent"), ("paused", "enable")]:
        _, response = prepare(agents, "agent.set_default", slug=slug)
        assert isinstance(response, Refuse) and expected in response.text.lower()
    with AgentsStore() as db:
        db.conn.execute("UPDATE agents SET is_default=0")
        db.conn.commit()
    _, response = prepare(agents, "agent.set_default", slug="sales")
    assert isinstance(response, Refuse) and "check which active agent" in response.text.lower()
