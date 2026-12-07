"""Engine changes bind the full reviewed roster and resulting journal group."""
from types import SimpleNamespace

import pytest
import yaml

from agents_store import AgentsStore
from test_propose_injection import ADMIN, site


@pytest.fixture
def engines(site, monkeypatch):
    import settings
    from services import chat_engine_switch as switch
    from services.config_state import read_file
    cfg = yaml.safe_load(read_file(settings.CONFIG_PATH))
    cfg["providers"]["backup"] = {"enabled":True,"type":"local","ws_url":"ws://127.0.0.1:9999"}
    from pathlib import Path
    Path(settings.CONFIG_PATH).write_text(yaml.safe_dump(cfg))
    monkeypatch.setattr(switch,"_backup",lambda: {"default":"backup","overrides":{},"version":1})
    monkeypatch.setattr(switch,"_healthy",lambda name,cfg: name in {"local","backup"})
    monkeypatch.setattr(switch,"_prepare_health",lambda names,cfg: None if all(switch._healthy(name,cfg) for name in names) else switch._HEALTH)
    from services import chat_engine_health as health
    monkeypatch.setattr(health,"receipt",lambda name,cfg,**kwargs: 1.0 if switch._healthy(name,cfg) else None)
    return switch, SimpleNamespace(on_behalf_of=ADMIN)


def test_prepare_binds_backup_not_model_selected_destination(engines):
    switch, person = engines
    bound = switch.prepare_switch(person,switch.SwitchInput(agents=["desk"],failing_engine="local"))
    assert bound.routes == {"desk":"backup"} and bound.snapshots and bound.config_hash
    assert switch.precheck(person,bound) is None
    assert "desk" in str(switch.preview(bound)) and "backup" in str(switch.preview(bound))
    assert switch.SwitchInput.model_json_schema()["additionalProperties"] is False


@pytest.mark.parametrize("fault", ["wrong_source","missing_backup","unhealthy","stale_snapshot"])
def test_invalid_switch_is_refused_without_any_write(engines,monkeypatch,fault):
    switch, person = engines
    args = switch.SwitchInput(agents=["desk"],failing_engine="local")
    if fault == "wrong_source": args = args.model_copy(update={"failing_engine":"other"})
    if fault == "missing_backup": monkeypatch.setattr(switch,"_backup",lambda:{"default":None,"overrides":{},"version":1})
    if fault == "unhealthy": monkeypatch.setattr(switch,"_healthy",lambda *args:False)
    if fault == "stale_snapshot":
        bound = switch.prepare_switch(person,args)
        with AgentsStore() as db: db.update("desk",voice="Other")
        assert switch.precheck(person,bound) is not None
    else:
        assert isinstance(switch.prepare_switch(person,args),switch.Refuse)
    with AgentsStore() as db: assert db.get_by_slug("desk")["provider"] == "local"


def test_multiple_agents_require_complete_current_source_set(engines):
    switch, person = engines
    with AgentsStore() as db:
        for slug in ("sales","support"):
            db.create(display_name=slug,slug=slug,provider="local",prompt="Help",greeting="Hello")
    assert isinstance(switch.prepare_switch(person,switch.SwitchInput(agents=["desk","sales"],failing_engine="local")),switch.Refuse)
    bound = switch.prepare_switch(person,switch.SwitchInput(agents=["desk","sales","support"],failing_engine="local"))
    assert len(bound.routes) == 3


def test_grouped_switch_back_checks_exact_revision_and_restores_entire_set(engines):
    switch, person = engines
    with AgentsStore() as db: db.create(display_name="Sales",slug="sales",provider="local",prompt="Help",greeting="Hello")
    bound = switch.prepare_switch(person,switch.SwitchInput(agents=["desk","sales"],failing_engine="local"))
    result = switch.execute(person,bound)
    assert "revision" in result.lower()
    from services.revisions import RevisionStore
    history = RevisionStore()
    row = history.last_committed("agent:desk")
    assert len(history.group(row.rev)) == 2
    back = switch.prepare_back(person,switch.BackInput(revision=row.rev))
    assert switch.precheck(person,back) is None
    assert "restored" in switch.execute(person,back).lower()
    with AgentsStore() as db:
        assert {db.get_by_slug(slug)["provider"] for slug in ("desk","sales")} == {"local"}


def test_switch_back_rejects_intervening_edit_even_on_an_unrelated_field(engines):
    switch, person = engines
    bound = switch.prepare_switch(person,switch.SwitchInput(agents=["desk"],failing_engine="local"))
    switch.execute(person,bound)
    from services.revisions import RevisionStore
    rev = RevisionStore().last_committed("agent:desk").rev
    with AgentsStore() as db: db.update("desk",voice="Other")
    assert isinstance(switch.prepare_back(person,switch.BackInput(revision=rev)),switch.Refuse)
    # Restore only fixture text invariant; no switch back was applied.


def test_config_only_health_is_never_serviceability(engines,monkeypatch):
    switch, person = engines
    monkeypatch.setattr(switch,"_healthy",switch.healthy)
    assert switch.healthy("backup",{"providers":{"backup":{"enabled":True,"type":"openai_realtime","api_key":"test"}}}) is False


def test_named_agent_needs_no_internal_source_engine_operand(engines):
    switch,person = engines
    bound = switch.prepare_switch(person,switch.SwitchInput(agents=["desk"]))
    assert bound.failing_engine == "local" and bound.routes == {"desk":"backup"}


def test_global_scope_binds_roster_even_when_it_starts_with_one_agent(engines):
    switch,person = engines
    bound = switch.prepare_switch(person,switch.SwitchInput(all_agents_on="local"))
    assert bound.entire_engine and bound.agents == ["desk"]
    with AgentsStore() as db: db.create(display_name="Sales",slug="sales",provider="local",prompt="Help",greeting="Hello")
    assert isinstance(switch.precheck(person,bound),switch.Refuse)


def test_per_agent_backups_can_switch_back_as_one_group(engines,monkeypatch):
    switch,person = engines
    import settings
    from pathlib import Path
    cfg = yaml.safe_load(Path(settings.CONFIG_PATH).read_text())
    cfg["providers"]["second"] = {"type":"local","enabled":True}
    Path(settings.CONFIG_PATH).write_text(yaml.safe_dump(cfg))
    monkeypatch.setattr(switch,"_backup",lambda:{"default":"backup","overrides":{"sales":"second"},"version":1})
    monkeypatch.setattr(switch,"_healthy",lambda *args:True)
    with AgentsStore() as db: db.create(display_name="Sales",slug="sales",provider="local",prompt="Help",greeting="Hello")
    bound = switch.prepare_switch(person,switch.SwitchInput(all_agents_on="local"))
    switch.execute(person,bound)
    from services.revisions import RevisionStore
    back = switch.prepare_back(person,switch.BackInput(revision=RevisionStore().last_committed("agent:desk").rev))
    assert not isinstance(back,switch.Refuse)
    assert "second" in str(switch.preview(back)) and "backup" in str(switch.preview(back))
    assert "restored" in switch.execute(person,back).lower()


def test_execute_race_returns_refuse_not_a_success_string(engines):
    switch,person = engines
    bound = switch.prepare_switch(person,switch.SwitchInput(agents=["desk"],failing_engine="local"))
    with AgentsStore() as db: db.update("desk",voice="Other")
    assert isinstance(switch.execute(person,bound),switch.Refuse)
