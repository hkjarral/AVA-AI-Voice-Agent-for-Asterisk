"""The deployment brief is deterministic, bounded, cached and carries no authority."""
import json

import pytest

from services import agent_brief


@pytest.fixture
def sources(monkeypatch):
    from assistant import dispatcher
    calls = []
    async def call_tool(actor, name, args, **_):
        calls.append(name)
        if name == "system_health":
            return {"state": "ready", "components": [{"name": "ai_engine", "state": "ready"}]}
        return {"agents": [{"slug": f"a{i}", "display_name": "Front desk " * 20, "provider": "openai_realtime",
                            "is_default": i == 0} for i in range(200)]}
    monkeypatch.setattr(dispatcher, "call_tool", call_tool)
    monkeypatch.setattr(agent_brief, "_version", lambda: "8.0.0")
    monkeypatch.setattr(agent_brief, "_calls", lambda actor: {"available": True, "first": None, "last": None, "last_30_days": {}})
    from services import entitlement
    monkeypatch.setattr(entitlement, "entitlement", lambda now=None: {"state": "trial", "days_left": 3, "expiring": True})
    import assistant.settings as settings
    monkeypatch.setattr(settings, "settings", lambda include_model=False: {"enabled": True, "provider": "openai_llm", "model": "m"})
    from services import bot_control
    monkeypatch.setattr(bot_control, "public", lambda: {"channel_state": "ready", "channels": {}})
    agent_brief._cache.clear()
    return calls


@pytest.mark.asyncio
async def test_brief_is_bounded_deterministic_and_cached(chat_site, sources):
    person = chat_site[2]
    first = await agent_brief.build(person)
    body = first["untrusted_deployment_brief"]
    assert body["version"] == "8.0.0" and body["licence"]["state"] == "trial"
    assert body["agents_truncated"] is True
    assert len(json.dumps(body, sort_keys=True, separators=(",", ":"))) <= agent_brief.MAX_CHARS
    assert "authority" not in body and "actions_available" not in json.dumps(body)
    count = len(sources)
    agent_brief._cache.clear()
    assert await agent_brief.build(person) == first
    assert await agent_brief.build(person) == first
    assert len(sources) == count * 2, "the second build within 60 s is served from cache"
