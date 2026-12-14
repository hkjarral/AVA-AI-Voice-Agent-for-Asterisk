"""Independent differential through real Stasis routing, provider factories, and overrides."""
import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.core.models import CallSession
from src.core.resolution_snapshot import selectors_for, snapshot_calls
from src import engine as engine_module
from tests.test_resolution_snapshot import RECORDINGS, load_install
from tests.test_routed_call_matrix import CORPUS
from tests.upgrade.legacy_probe import engine_for


async def live_text(engine, session, context):
    def render(value):
        return engine._apply_prompt_template_substitution(value, session)
    if session.pipeline_name:
        name = session.pipeline_name
        resolution = engine.pipeline_orchestrator.get_pipeline(session.call_id, name)
        greeting, _ = engine_module.pipeline_greeting(context, engine.config.llm, render)
        prompt, _ = engine_module.pipeline_prompt(context, resolution.llm_options or {}, engine.config.llm, name, render)
        if prompt and session.is_outbound:
            prompt = engine._append_outbound_custom_vars_to_prompt(prompt, session.outbound_custom_vars)
        return greeting, prompt
    provider = engine.provider_factories[session.provider_name]()
    engine._apply_provider_overrides(provider, session)
    kind = engine.provider_kinds[session.provider_name]
    if kind == "deepgram":
        class Delivered(Exception):
            pass
        provider.websocket = SimpleNamespace(send=AsyncMock(side_effect=Delivered))
        with pytest.raises(Delivered):
            await provider._configure_agent()
        wire = json.loads(provider.websocket.send.await_args.args[0])["agent"]
        return wire["greeting"], wire["think"]["prompt"]
    if kind == "elevenlabs_agent":
        provider._ws, provider._connected = SimpleNamespace(send=AsyncMock()), True
        values = engine._agent_provider_text(context, session)
        await provider._send_session_config({"caller_name":session.caller_name, "caller_id":session.caller_number,
                                            "instructions":values.get("prompt"), "greeting":values.get("greeting")})
        if not provider._ws.send.await_args:
            return None, None
        agent = json.loads(provider._ws.send.await_args.args[0]).get("conversation_config_override", {}).get("agent", {})
        return agent.get("first_message"), (agent.get("prompt") or {}).get("prompt")
    greeting = provider._initial_greeting if kind == "local" else getattr(provider.config, "greeting", None)
    return (greeting or "").strip() or None, getattr(provider.config, "instructions", None) or None


async def through_runtime(config, source, calls):
    engine = await engine_for(config, source.path)
    engine.vad_manager = None
    rows = []
    for case in calls:
        ident = case["id"]
        session = CallSession(call_id=ident, caller_channel_id=ident, provider_name=config.default_provider,
                              caller_name=case.get("caller_name"), caller_number=case.get("caller_number"),
                              is_outbound=case.get("entry") == "outbound",
                              outbound_custom_vars=case.get("outbound_custom_vars", {}))
        engine.ari_client.values = {case["selector"]:case["selector_value"], "AI_PROVIDER":case.get("ai_provider")}
        await engine.session_store.upsert_call(session)
        await engine._resolve_audio_profile(session, ident)
        ok = not session.context_resolution_error and await engine._select_stasis_destination(session, ident)
        row = dict(id=ident, agent=None, provider=None, pipeline=None, greeting=None, prompt=None)
        if ok:
            ctx = engine.transport_orchestrator.get_context_config(session.context_name, session.routing_method)
            row.update(agent=ctx.agent_slug if ctx else None, pipeline=session.pipeline_name,
                       provider=None if session.pipeline_name else session.provider_name)
            row["greeting"], row["prompt"] = await live_text(engine, session, ctx)
        rows.append(row)
    return rows


@pytest.mark.asyncio
@pytest.mark.parametrize('recording', [*RECORDINGS, CORPUS / "expected.json"], ids=lambda path:path.parent.name+'/'+path.name)
async def test_every_snapshot_matches_the_running_selector_and_configured_adapter(tmp_path, recording, monkeypatch):
    config, source = load_install(recording, tmp_path, monkeypatch)
    if recording.parent == CORPUS:
        calls = json.loads((CORPUS / 'calls.json').read_text())
    else:
        calls = [dict(id=f"case-{i}", selector=key, selector_value=value)
                 for i,(key,value) in enumerate(selectors_for(source, config.contexts))]
    live = await through_runtime(config, source, calls)
    assert snapshot_calls(config, source, calls) == live


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["greeting", "prompt"])
@pytest.mark.parametrize("value", ["", "Stored for {caller_name}"])
async def test_verified_agent_text_through_actual_provider_and_pipeline(field, value, tmp_path, monkeypatch):
    from src.core.agent_text_markers import text_hash
    config, source = load_install(CORPUS / "expected.json", tmp_path, monkeypatch)
    with sqlite3.connect(source.path) as db:
        db.execute(f"UPDATE agents SET {field}=?, {field}_owned_at=?, {field}_owned_hash=? WHERE slug=?",
                   (value, "2026-01-01T00:00:00Z", text_hash(value), "personal_desk"))
    cases = [row for row in json.loads((CORPUS / "calls.json").read_text()) if row["selector_value"] == "personal_desk"]
    assert snapshot_calls(config, source, cases) == await through_runtime(config, source, cases)


@pytest.mark.asyncio
@pytest.mark.parametrize("seam", ["selector", "profile", "destination", "prepare", "apply", "pipeline_prompt",
                                  "pipeline_greeting", "render"])
async def test_differential_detects_a_changed_call_path(seam, monkeypatch, tmp_path):
    from src.engine import Engine
    config, source = load_install(CORPUS / "expected.json", tmp_path, monkeypatch)
    cases = json.loads((CORPUS / "calls.json").read_text())
    correct = snapshot_calls(config, source, cases)
    if seam == "selector":
        monkeypatch.setattr(engine_module, "agent_selector", lambda *args: ("personal_desk", "ai_agent"))
    elif seam == "profile":
        original = Engine._resolve_audio_profile
        async def profile(self, session, ident):
            await original(self, session, ident)
            session.context_resolution_error = "sentinel rejection"
        monkeypatch.setattr(Engine, "_resolve_audio_profile", profile)
    elif seam == "destination":
        monkeypatch.setattr(Engine, "_select_stasis_destination", AsyncMock(return_value=False))
    elif seam == "prepare":
        monkeypatch.setattr(Engine, "_agent_provider_text", lambda *args: {"greeting":"changed selector text"})
    elif seam == "apply":
        original = Engine._apply_provider_overrides
        def apply(self, provider, session):
            original(self, provider, session)
            provider.config.greeting = "changed provider output"
        monkeypatch.setattr(Engine, "_apply_provider_overrides", apply)
    elif seam == "render":
        monkeypatch.setattr(Engine, "_apply_prompt_template_substitution", lambda *args: "changed rendering")
    else:
        monkeypatch.setattr(engine_module, seam, lambda *args: ("changed pipeline text", "agent"))
    assert correct != await through_runtime(config, source, cases)
