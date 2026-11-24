from dataclasses import replace
from types import SimpleNamespace as NS

import pytest

from src.core.route_persona import observe_text, resolve_persona
from src.core.transport_orchestrator import ContextConfig
from src.config import LLMConfig
from src.engine import Engine


@pytest.mark.parametrize("kind", ["deepgram", "openai_realtime", "grok", "local", "google_live", "elevenlabs_agent"])
def test_owned_blank_is_call_local_and_unmarked_field_keeps_its_legacy_route(kind):
    config = NS(providers={"voice": {"type": kind, "greeting": "Old greeting", "instructions": "Still inherited"}},
                llm=NS(initial_greeting="Old fallback", prompt="Global prompt"))
    legacy = ContextConfig()
    owned = replace(legacy, greeting_owned_at="migration")
    expected = LLMConfig().initial_greeting if kind in {"deepgram", "openai_realtime", "grok"} else None
    first = resolve_persona(config, legacy, "voice", None)
    second = resolve_persona(config, owned, "voice", None)
    assert (second.greeting, second.greeting_source) == (expected, "builtin")
    assert second.prompt == first.prompt
    assert config.providers["voice"]["greeting"] == "Old greeting"
    assert resolve_persona(config, legacy, "voice", None) == first

    engine = object.__new__(Engine)
    session = NS(call_id="synthetic", provider_name="voice", transport_profile=None)
    session.provider_overrides = engine._agent_provider_text(owned, session)
    provider = NS(provider_kind=kind, config=NS(greeting="Old greeting", instructions="Still inherited"))
    engine._apply_provider_overrides(provider, session)
    assert provider.config.greeting == expected
    assert provider.config.instructions == "Still inherited"


def test_pipeline_owned_blank_ignores_legacy_pipeline_prompt_and_global_greeting():
    config = NS(llm=NS(initial_greeting="Inherited", prompt="Global"),
                pipelines={"tour": NS(options={"llm": {"system_prompt": "Pipeline legacy"}})})
    context = ContextConfig(greeting_owned_at="edit", prompt_owned_at="edit")
    selected = resolve_persona(config, context, None, "tour")
    assert (selected.greeting, selected.prompt) == (LLMConfig().initial_greeting, LLMConfig().prompt)
    assert selected.greeting_source == selected.prompt_source == "builtin"
    explicit = replace(context, prompt="Hello {caller_name}")
    assert resolve_persona(config, explicit, None, "tour").prompt_source == "agent"
    assert observe_text(config, explicit, None, "tour")["greeting"] == selected.greeting


def test_deprecation_report_preserves_partial_ownership_and_missing_db(tmp_path, monkeypatch):
    from pathlib import Path

    from admin_ui.backend.agents_store import AgentsStore
    from src.config import load_config
    from src.core.agent_text_ownership import ownership_report

    monkeypatch.setenv("ASTERISK_ARI_USERNAME", "fixture")
    monkeypatch.setenv("ASTERISK_ARI_PASSWORD", "fixture")
    fixture = Path(__file__).parent / "fixtures/resolution/mixed"
    cfg = load_config(str(fixture / "ai-agent.yaml"))
    path = tmp_path / "agents.db"
    blank = ownership_report(cfg, path)
    assert blank["unmanaged_routes"] and not blank["deprecations"] and not path.exists()
    with AgentsStore(str(path)) as store:
        store.conn.executescript((fixture / "agents.sql").read_text())
        before = ownership_report(cfg, path)
        assert {a["slug"] for a in before["usage"]["providers.desk_voice.greeting"]} >= {"entry_desk", "tour_start"}
        assert before["agent_text"]["entry_desk"]["greeting"]["routes"]
        columns = {c[1] for c in store.conn.execute("PRAGMA table_info(agents)")}
        if "greeting_owned_at" not in columns:
            store.conn.execute("ALTER TABLE agents ADD COLUMN greeting_owned_at TEXT")
        store.conn.execute("UPDATE agents SET greeting_owned_at='test',greeting='Selected greeting'")
        store.conn.commit()
        after = ownership_report(cfg, path)
        assert "providers.desk_voice.greeting" in after["deprecations"]
        assert "providers.guide_voice.instructions" not in after["deprecations"]
        assert after["agent_text"]["entry_desk"]["greeting"] == {"owned": True, "routes": []}
        assert "Selected greeting" not in repr(after)
        assert "providers.desk_voice.greeting" not in after["usage"]


@pytest.mark.asyncio
async def test_engine_deprecation_section_is_private_and_returns_only_keys(monkeypatch):
    import json
    from unittest.mock import AsyncMock, Mock
    engine = object.__new__(Engine)
    query = NS(query={"section": "deprecations"})
    engine._is_request_authorized = Mock(return_value=False)
    engine._agent_text_deprecations = AsyncMock(return_value=["llm.prompt"])
    response = await engine._config_state_handler(query)
    assert response.status == 403
    engine._agent_text_deprecations.assert_not_awaited()
    engine._is_request_authorized.return_value = True
    response = await engine._config_state_handler(query)
    assert response.status == 200
    assert json.loads(response.body) == {"section": "deprecations", "deprecations": ["llm.prompt"]}


@pytest.mark.parametrize("field", ["greeting", "prompt"])
def test_old_writer_cleared_or_changed_text_is_observed_before_admin_reconciliation(tmp_path, field):
    import sqlite3
    from src.core.agent_store import EngineAgentStore
    from src.core.agent_text_markers import text_hash, owns_text
    from admin_ui.backend.agents_store import AgentsStore

    path = tmp_path / "agents.db"
    with AgentsStore(str(path)) as admin:
        admin._create(slug="desk", display_name="Desk", provider="desk", prompt="Old prompt", greeting="Old greeting")
        admin.conn.commit()
    with sqlite3.connect(path) as db:
        cols = {c[1] for c in db.execute("PRAGMA table_info(agents)")}
        if field + "_owned_hash" not in cols:
            db.execute(f"ALTER TABLE agents ADD COLUMN {field}_owned_hash TEXT")
        value = db.execute(f"SELECT {field} FROM agents").fetchone()[0]
        db.execute(f"UPDATE agents SET {field}_owned_at=?,{field}_owned_hash=?", ("original", text_hash(value)))
        db.commit()
        store = EngineAgentStore(str(path))
        assert getattr(store.resolve("desk"), field + "_owned_at") == "original"
        for new in ["", "Old writer changed this"]:
            db.execute(f"UPDATE agents SET {field}=?", (new,))
            db.commit()
            db.row_factory = sqlite3.Row
            raw = dict(db.execute("SELECT * FROM agents").fetchone())
            assert not owns_text(raw, field)
            context = store.resolve("desk")
            assert not getattr(context, field + "_owned_at") and getattr(context, field) == new
        db.execute(f"UPDATE agents SET {field}='', {field}_owned_hash=?", (text_hash(None),))
        db.commit()
        assert getattr(store.resolve("desk"), field + "_owned_at") == "original"


@pytest.mark.asyncio
async def test_shadowed_setting_warning_contains_actual_dotted_key(monkeypatch):
    from unittest.mock import AsyncMock, Mock
    from src import engine as runtime
    from src.core import legacy_agent_migration

    class BeforeProviderStart(Exception):
        pass

    warning = Mock()
    monkeypatch.setattr(runtime.logger, "warning", warning)
    monkeypatch.setattr(legacy_agent_migration, "ensure_legacy_contexts_imported", lambda *a, **kw: {})
    subject = object.__new__(Engine)
    subject.config = NS(contexts={}, deprecated_settings=())
    subject._agent_text_deprecations = AsyncMock(return_value=["providers.desk.greeting"])
    subject._load_providers = AsyncMock(side_effect=BeforeProviderStart)
    with pytest.raises(BeforeProviderStart):
        await subject.start()
    assert any("providers.desk.greeting is no longer used" in call.args[0] for call in warning.call_args_list)
