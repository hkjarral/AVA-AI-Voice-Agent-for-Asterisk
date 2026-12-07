import pytest

from assistant.dispatcher import ToolError, call_tool
from assistant.testing import FakePrincipal
from services.config_actor import SYSTEM
from services.config_diff import SECRET
from services.revisions import RevisionStore
from services.principal import Principal

READ = FakePrincipal("config.read")
ADMIN = Principal("user", "fixture", "fixture", frozenset({"config.read"}), True)


@pytest.mark.asyncio
async def test_missing_journal_stays_absent_and_returns_empty_page_and_missing_detail(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTS_DB_PATH", str(tmp_path / "operator" / "agents.db"))
    assert await call_tool(READ, "list_changes", {}) == {"revisions": [], "next_before": None}
    assert await call_tool(READ, "get_change", {"rev": 9}) == {"found": False, "revision": None}
    assert list(tmp_path.iterdir()) == []


@pytest.mark.asyncio
async def test_journal_filter_cursor_and_redacted_detail_without_refresh(monkeypatch):
    from services import config_writers
    def refuse_refresh():
        pytest.fail("The assistant must read existing history without reconciling writes.")
    monkeypatch.setattr(config_writers, "refresh_history", refuse_refresh)
    store = RevisionStore()
    def create(target, path, value):
        changes = [{"path": path, "before": value, "after": value}]
        rev = store.begin(target=target, actor=SYSTEM, summary="Fixture", changes=changes,
                          inverse=changes, base_hash="before", new_hash="after",
                          has_secret_change=value == SECRET)
        store.commit(rev)
        return rev
    old = create("yaml", "vad.enabled", True)
    create("agent:demo", "display_name", "Fixture")
    latest = create("yaml", "api_key", SECRET)
    page = await call_tool(READ, "list_changes", {"target": "yaml", "limit": 1})
    assert page["next_before"] == latest
    assert [row["rev"] for row in page["revisions"]] == [latest]
    second = await call_tool(READ, "list_changes", {"target": "yaml", "before": latest, "limit": 1})
    assert [row["rev"] for row in second["revisions"]] == [old] and second["next_before"] is None
    result = await call_tool(READ, "get_change", {"rev": latest})
    assert result["found"] and result["revision"]["has_secret_change"]
    assert result["revision"].keys() == page["revisions"][0].keys() | {"changes"}
    assert set(result["revision"]["changes"][0]) == {"path", "before", "after"}
    assert await call_tool(READ, "get_change", {"rev": latest+1}) == {"found": False, "revision": None}


@pytest.mark.asyncio
@pytest.mark.parametrize(("tool", "args"), [
    ("list_changes", {"limit": 51}), ("list_changes", {"before": -1}),
    ("list_changes", {"target": "x"*513}), ("get_change", {"rev": 2**63}),
])
async def test_change_bounds(tool, args):
    with pytest.raises(ToolError, match="bad_args"):
        await call_tool(READ, tool, args)


@pytest.mark.asyncio
async def test_engine_reporting_and_ordinary_connection_credentials_are_safe_through_read_tools(tmp_path, monkeypatch):
    from services.env_writes import patch_env
    path = tmp_path / ".env"
    path.write_text("CACHE_URL=redis://worker:synthetic-old@fixture.invalid/0\n")
    rev, _ = patch_env({"CACHE_URL": "redis://worker:synthetic-new@fixture.invalid/0",
                        "AAVA_EXPORT_DB_URL": "sqlite:////fixture/private-report.db"},
                       actor=SYSTEM, summary="Change fixture storage", path=path)
    assert rev
    status = await call_tool(READ, "list_changes", {"target": "env"})
    assert status["revisions"][0]["rev"] == rev
    response = await call_tool(ADMIN, "get_change", {"rev": rev})
    row = response["revision"]
    assert row["has_secret_change"]
    assert row["changes"] == [
        {"path": "AAVA_EXPORT_DB_URL", "before": "[REDACTED]", "after": "[REDACTED]"},
        {"path": "CACHE_URL", "before": {"secret": True}, "after": {"secret": True}},
    ]
    for artifact in tmp_path.glob("config_revisions.db*"):
        assert b"synthetic-new" not in artifact.read_bytes()
        assert b"synthetic-old" not in artifact.read_bytes()


@pytest.mark.asyncio
@pytest.mark.parametrize("incomplete", ["old_schema", "pending_cleanup", "future_schema", "empty"])
async def test_read_tools_leave_unready_journals_untouched(tmp_path, incomplete):
    import sqlite3
    from contextlib import closing
    store = RevisionStore(read_only=True)
    with closing(sqlite3.connect(store.path)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        if incomplete != "empty":
            db.execute("CREATE TABLE schema_migrations(version INTEGER)")
            version = {"old_schema": 5, "pending_cleanup": 6, "future_schema": 7}[incomplete]
            db.execute("INSERT INTO schema_migrations VALUES (?)", (version,))
            db.execute("CREATE TABLE revision_privacy_cleanup(version INTEGER)")
            if incomplete == "pending_cleanup":
                db.execute("INSERT INTO revision_privacy_cleanup VALUES (6)")
        db.commit()
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    for name, args in [("list_changes", {}), ("get_change", {"rev": 1})]:
        assert await call_tool(READ, name, args) == {"available": False, "reason": "journal_not_ready"}
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before


@pytest.mark.asyncio
async def test_read_tools_use_the_current_wal_snapshot_and_wait_for_its_privacy_upgrade():
    import sqlite3
    from contextlib import closing

    store = RevisionStore()
    rev = store.begin(target="yaml", actor=SYSTEM, summary="Initial",
                      changes=[], inverse=[], has_secret_change=False, base_hash="a", new_hash="b")
    store.commit(rev)
    with closing(sqlite3.connect(store.path)) as writer:
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("UPDATE config_revisions SET summary='Current generation' WHERE rev=?", (rev,))
        writer.commit()
        result = await call_tool(ADMIN, "get_change", {"rev": rev})
        assert result["revision"]["summary"] == "Current generation"

        writer.execute("INSERT INTO revision_privacy_cleanup VALUES (6)")
        writer.execute("UPDATE config_revisions SET summary='synthetic unsanitized history' WHERE rev=?", (rev,))
        writer.commit()
        assert await call_tool(READ, "get_change", {"rev": rev}) == {"available": False, "reason": "journal_not_ready"}
        assert await call_tool(READ, "list_changes", {}) == {"available": False, "reason": "journal_not_ready"}
        assert writer.execute("SELECT version FROM revision_privacy_cleanup").fetchone() == (6,)


def test_v1_large_change_preserves_other_edits_and_truncation_metadata():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api import v1
    from services.principal import get_principal

    store = RevisionStore()
    previous = "Earlier fictional prompt. " * 1600
    updated = "Updated fictional prompt. " * 1600
    values = [{"path":"llm.prompt","before":previous,"after":updated},
              {"path":"voice","before":"voice-one","after":"voice-two"}]
    rev = store.begin(target="yaml", actor=SYSTEM, summary="Synthetic settings", changes=values, inverse=[],
                      base_hash="previous", new_hash="updated", has_secret_change=False)
    store.commit(rev)
    app = FastAPI()
    app.include_router(v1.router, prefix="/api/v1")
    app.dependency_overrides[get_principal] = lambda: ADMIN
    with TestClient(app) as client:
        response = client.get(f"/api/v1/changes/{rev}")
    assert response.status_code == 200
    result = response.json()
    assert result["truncated"] is True and result["revision"]["changes"][1] == values[1]
    field = result["revision"]["changes"][0]
    assert field["before"]["original_length"] == len(previous)
    assert field["after"]["original_length"] == len(updated)
