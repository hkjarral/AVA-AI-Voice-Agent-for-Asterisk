from types import SimpleNamespace as NS

import pytest

from src.core.agent_text_ownership import assess_agent_text


def installation():
    return NS(providers={
        "entry": {"type": "openai_realtime", "greeting": "Hello desk", "instructions": "Identify desk"},
        "guide": {"type": "openai_realtime", "greeting": "Welcome to tours", "instructions": "Offer a tour"},
    }, llm=NS(initial_greeting="Switchboard", prompt="Guide callers"),
              pipelines={"tour": NS(options={})})


def test_override_routes_and_literal_templates_keep_live_inheritance():
    cfg = installation()
    cfg.providers["entry"]["greeting"] = "Hello {caller_name}"
    result = assess_agent_text(cfg, {"greeting": None, "prompt": ""})
    assert not result["greeting"].materializable and not result["prompt"].materializable
    assert [(route.name, route.value) for route in result["greeting"].routes] == [
        ("entry", "Hello {caller_name}"), ("guide", "Welcome to tours"), ("tour", "Switchboard")]
    assert result["greeting"].sources == ("provider:entry", "provider:guide", "llm_defaults")


@pytest.mark.parametrize("template", ["Hello {caller_name}", "At {today}", "With {customer.name}"])
def test_identical_literal_provider_templates_still_change_under_old_agent_rendering(template):
    cfg = installation()
    cfg.pipelines = {}
    for block in cfg.providers.values():
        block["greeting"] = template
        block["instructions"] = "An equal fixed prompt"
    decisions = assess_agent_text(cfg, {})
    assert not decisions["greeting"].materializable
    assert not decisions["prompt"].materializable  # Outbound lead context is agent-only on full providers.


def test_pipeline_global_templates_are_already_rendered_for_every_caller():
    cfg = installation()
    cfg.providers = {}
    cfg.llm.initial_greeting = "Hello {caller_name}"
    assert assess_agent_text(cfg, {})["greeting"].materializable
    cfg.pipelines["tour"].options = {"llm": {"system_prompt": "Call {caller_name}"}}
    assert not assess_agent_text(cfg, {})["prompt"].materializable


def test_unknown_hosted_persona_is_never_copied_and_existing_agent_fields_are_independent():
    cfg = installation()
    cfg.providers = {"hosted": {"type": "elevenlabs_agent"}}
    cfg.pipelines = {}
    result = assess_agent_text(cfg, {"prompt": "Existing {caller_name}"})
    assert not result["greeting"].materializable
    assert result["prompt"].materializable and result["prompt"].value == "Existing {caller_name}"
    assert result["prompt"].sources == ("agent",)


def test_outbound_lead_metadata_changes_the_rollback_prompt_even_for_fixed_text():
    from src.engine import Engine
    from src.core.transport_orchestrator import ContextConfig

    engine = object.__new__(Engine)
    session = NS(call_id="fixture", is_outbound=True, outbound_custom_vars={"room": "foyer"})
    cfg = installation()
    cfg.providers = {"entry": {"type": "openai_realtime", "instructions": "Identify desk"}}
    cfg.pipelines = {}
    inherited = engine._agent_provider_text(ContextConfig(), session)
    copied = engine._agent_provider_text(ContextConfig(prompt="Identify desk"), session)
    assert "prompt" not in inherited and "foyer" in copied["prompt"]
    assert not assess_agent_text(cfg, {})["prompt"].materializable


def test_environment_backed_greeting_stays_live_without_exposing_its_value(tmp_path, monkeypatch):
    from src.config import load_config
    from pathlib import Path

    source = Path(__file__).parent / "fixtures/resolution/inheriting_agents/ai-agent.yaml"
    path = tmp_path / "ai-agent.yaml"
    path.write_text(source.read_text().replace("Welcome to the demonstration reception desk.", "${PRIVATE_FIXTURE}"))
    monkeypatch.setenv("ASTERISK_ARI_USERNAME", "fixture")
    monkeypatch.setenv("ASTERISK_ARI_PASSWORD", "fixture")
    monkeypatch.setenv("PRIVATE_FIXTURE", "private-synthetic-value")
    cfg = load_config(str(path))
    assert cfg.providers["desk_voice"]["greeting"] == "private-synthetic-value"
    decisions = assess_agent_text(cfg, {})
    assert not decisions["greeting"].materializable
    assert "private-synthetic-value" not in repr(decisions)
    assert any(route.environment_managed for route in decisions["greeting"].routes)


def test_frozen_rollback_calls_keep_both_callers_and_all_three_destinations(monkeypatch):
    import json
    from pathlib import Path
    from src.config import load_config
    from src.core.route_persona import _resolve
    from src.core.prompt_template import render_call_template
    from src.core.transport_orchestrator import ContextConfig

    folder = Path(__file__).parent / "fixtures/resolution/mixed"
    monkeypatch.setenv("ASTERISK_ARI_USERNAME", "fixture")
    monkeypatch.setenv("ASTERISK_ARI_PASSWORD", "fixture")
    cfg = load_config(str(folder / "ai-agent.yaml"))
    cfg.providers["guide_voice"].update(greeting="Welcome to tours", instructions="Offer a tour")
    context = ContextConfig(provider="desk_voice")
    rows = json.loads((folder / "override-calls.json").read_text())
    assert len(rows) == 12
    for row in rows:
        suffix = "{caller_name}" if row["shape"] == "literal" else "desk"
        cfg.providers["desk_voice"].update(greeting="Hello " + suffix, instructions="Identify " + suffix)
        assert all(not decision.materializable for decision in assess_agent_text(cfg, {}).values())
        route = row["destination"]
        pipeline = route in cfg.pipelines
        session = NS(call_id="synthetic", caller_name=row["caller"])
        selected = _resolve(cfg, context, None if pipeline else route, route if pipeline else None,
                            lambda text: render_call_template(text, session))
        assert (selected.greeting, selected.prompt) == (row["greeting"], row["prompt"])
