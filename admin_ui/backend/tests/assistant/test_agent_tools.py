import sqlite3
from contextlib import closing

import pytest

from assistant.dispatcher import ToolError, call_tool
from assistant.testing import FakePrincipal

READ = FakePrincipal("config.read")


@pytest.mark.asyncio
async def test_legacy_agent_directory_pages_and_resolves_without_migration(tmp_path, monkeypatch):
    path = tmp_path / "legacy.db"
    monkeypatch.setenv("AGENTS_DB_PATH", str(path))
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE agents(slug TEXT,display_name TEXT,provider TEXT,"
                   "audio_profile TEXT,is_active INTEGER,is_default INTEGER,prompt TEXT)")
        db.executemany("INSERT INTO agents VALUES(?,?,'local','phone',1,0,'private text')",
                       [("beta", "Beta"), ("alpha", "Alpha")])
    first = await call_tool(READ, "list_agents", {"limit": 1})
    assert first == {"agents": [{"slug": "alpha", "display_name": "Alpha", "provider": "local",
                                 "voice": None, "audio_profile": "phone", "is_active": True,
                                 "is_default": False}], "next_after": "alpha"}
    second = await call_tool(READ, "list_agents", {"limit": 1, "after": first["next_after"]})
    assert second["next_after"] is None
    assert await call_tool(READ, "get_agent", {"slug": "beta"}) == {"found": True, "agent": second["agents"][0]}
    assert await call_tool(READ, "get_agent", {"slug": "absent"}) == {"found": False, "agent": None}
    with closing(sqlite3.connect(path)) as db:
        assert "voice" not in {row[1] for row in db.execute("PRAGMA table_info(agents)")}


@pytest.mark.asyncio
@pytest.mark.parametrize(("tool", "args"), [
    ("list_agents", {"limit": 51}), ("list_agents", {"limit": 0}),
    ("list_agents", {"after": "a" * 129}), ("get_agent", {"slug": ""}),
])
async def test_agent_bounds(tool, args):
    with pytest.raises(ToolError, match="bad_args"):
        await call_tool(READ, tool, args)


@pytest.mark.asyncio
async def test_current_agent_omits_private_operator_fields():
    from agents_store import AgentsStore
    with AgentsStore() as store:
        store.create(slug="fixture", display_name="Fixture agent", provider="local", prompt="Hi",
                     notes="private note", extra_json='{"api_key":"fixture-private"}')
    row = (await call_tool(READ, "get_agent", {"slug": "fixture"}))["agent"]
    assert row["display_name"] == "Fixture agent"
    assert row.keys() == {"slug", "display_name", "voice", "provider", "is_active", "is_default", "audio_profile"}
    assert "fixture-private" not in str(row) and "private note" not in str(row)
