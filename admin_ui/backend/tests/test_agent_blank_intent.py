"""Manual create and blank-field ownership on production Admin writers."""
from types import SimpleNamespace as NS
import pytest
from agents_store import AgentsStore
from api import agents
from src.core.agent_text_markers import owns_text
from src.core.agent_text_ownership import ownership_report, assess_agent_text


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    path = tmp_path / "agents.db"
    monkeypatch.setenv("AGENTS_DB_PATH",str(path))
    from services import agent_references
    monkeypatch.setattr(agent_references,"_current_config",lambda:{"providers":{"desk":{}}})
    return path


def test_untouched_blank_create_keeps_both_fields_unowned_and_can_be_adopted_independently(isolated):
    created = agents.create_agent(agents.AgentIn(display_name="Visitor",provider="desk",greeting="",prompt=""),None)
    with AgentsStore(str(isolated)) as store:
        row = store.get_by_slug(created["slug"])
    for field in ("greeting","prompt"):
        assert not row[field] and row[field+"_owned_at"] is None and row[field+"_owned_hash"] is None
    result = agents.patch_agent(created["slug"],agents.AgentPatch(text_modes={"greeting":"builtin"}))
    assert owns_text(result,"greeting") and not owns_text(result,"prompt")
    result = agents.patch_agent(created["slug"],agents.AgentPatch(notes="Only this note",greeting="",prompt=""))
    assert owns_text(result,"greeting") and not owns_text(result,"prompt")
    result = agents.patch_agent(created["slug"],agents.AgentPatch(text_modes={"greeting":"inherit"}))
    assert not owns_text(result,"greeting")


def test_explicit_builtin_can_be_chosen_on_create_without_claiming_sibling(isolated):
    result=agents.create_agent(agents.AgentIn(display_name="Manual",provider="desk",greeting="",prompt="",text_modes={"prompt":"builtin"}),None)
    assert owns_text(result,"prompt") and not owns_text(result,"greeting")


def test_disabled_provider_preserves_future_inheritance_and_named_usage(isolated):
    agents.create_agent(agents.AgentIn(display_name="Desk",provider="desk",greeting="",prompt=""),None)
    cfg=NS(providers={"desk":{"type":"openai_realtime","greeting":"Hello day","instructions":"Day"},
        "night":{"type":"openai_realtime","enabled":False,"greeting":"Hello night","instructions":"Night"}},
        pipelines={},llm=NS(initial_greeting=None,prompt=None),
        _declared_persona_keys={"providers.night.greeting","providers.night.instructions"})
    assert not assess_agent_text(cfg, {})["greeting"].materializable
    report=ownership_report(cfg,isolated)
    assert report["usage"]["providers.night.greeting"]==[{"slug":"desk","display_name":"Desk"}]
    assert "providers.night.greeting" not in report["deprecations"]
    assert report["agent_text"]["desk"]["greeting"]["routes"][-1]["provider_disabled"] is True


def test_repeated_explicit_builtin_is_idempotent_and_conflicting_text_is_rejected(isolated):
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        agents.AgentPatch(greeting="A real greeting",text_modes={"greeting":"builtin"})
    row=agents.create_agent(agents.AgentIn(display_name="Replay",provider="desk",prompt="",text_modes={"greeting":"builtin"}),None)
    repeated=agents.patch_agent(row["slug"],agents.AgentPatch(text_modes={"greeting":"builtin"}))
    assert repeated["greeting_owned_at"]==row["greeting_owned_at"]
