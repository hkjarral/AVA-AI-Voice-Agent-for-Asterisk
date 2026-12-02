from datetime import datetime, timezone
from types import SimpleNamespace
import sqlite3

import pytest

from services import oneshot_controls as facade
REAL_FLUSH = facade.flush_audit
REAL_AGENTS = facade._agents
REAL_ELIGIBLE = facade._eligible_agents


@pytest.fixture
def settings(tmp_path, monkeypatch):
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(tmp_path / "history.db"))
    monkeypatch.setattr(facade, "_zone", lambda: "America/Los_Angeles")
    monkeypatch.setattr(facade, "flush_audit", lambda: None)
    monkeypatch.setattr(facade, "_eligible_agents", lambda: [])
    monkeypatch.setattr(facade, "_agents", lambda: [])
    monkeypatch.setattr(facade, "_accounts", lambda: [SimpleNamespace(id="caller", username="Caller", disabled=False,
        is_recovery=False, capabilities={"outbound.call"})])
    return SimpleNamespace(id="admin", name="Operator")


def test_editor_stale_write_and_dnc_journal(settings):
    before = facade.view()
    assert before["settings"]["timezone"] == "America/Los_Angeles"
    assert before["settings"]["window_start"] is None
    values = {key: before["settings"][key] for key in facade.SETTING_FIELDS}
    values.update(window_start="09:00", window_end="17:00")
    saved = facade.configure(values, {"caller": 3}, expected=1, actor=settings)
    assert saved["settings"]["version"] == 2
    with pytest.raises(facade.Stale):
        facade.configure(values, {}, expected=1, actor=settings)
    result = facade.suppress("+1 (555) 123-4567", expected=2, actor=settings)
    assert result["suppressed"] == ["15551234567"]
    with facade.connection() as db:
        rows = db.execute("SELECT summary,changes FROM chat_calling_audit").fetchall()
        assert len(rows) == 2
        assert all("15551234567" not in row[1] for row in rows)


def test_invalid_account_override_and_limits_refuse(settings):
    values = {key: facade.view()["settings"][key] for key in facade.SETTING_FIELDS}
    with pytest.raises(ValueError):
        facade.configure(values, {"deleted": 5}, expected=1, actor=settings)
    values["ring_timeout_seconds"] = 61
    with pytest.raises(ValueError):
        facade.configure(values, {}, expected=1, actor=settings)


def test_calling_http_contract_and_session_only_authority(settings):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api.chat_calling import router
    from services.principal import Principal, get_principal
    actor = Principal("user", "admin", "Operator", frozenset({"config.approve"}), True)
    app = FastAPI()
    app.include_router(router, prefix="/api/chat")
    app.dependency_overrides[get_principal] = lambda: actor
    client = TestClient(app)
    assert client.get("/api/chat/calling").status_code == 200
    snapshot = client.get("/api/chat/calling").json()["settings"]
    values = {key: snapshot[key] for key in facade.SETTING_FIELDS}
    payload = {**values, "expected": snapshot["version"], "account_caps": {}}
    assert client.put("/api/chat/calling", json={**payload, "force": True}).status_code == 422
    assert client.put("/api/chat/calling", json=payload).status_code == 200
    assert client.put("/api/chat/calling/suppression", json={"number":"+15551234567", "expected":1}).status_code == 200
    for denied in (Principal("token", "token", "Token", actor.capabilities, True),
                   Principal("user", "viewer", "Viewer", frozenset({"config.read"}), False)):
        app.dependency_overrides[get_principal] = lambda: denied
        assert client.get("/api/chat/calling").status_code == 403
        assert client.put("/api/chat/calling", json=payload).status_code == 403


def test_periodic_flush_never_creates_missing_history_db(settings, tmp_path, monkeypatch):
    path = tmp_path / "missing" / "history.db"
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(path))
    REAL_FLUSH()
    assert not path.parent.exists()


def _roster(tmp_path, monkeypatch, *rows, name="agents.db"):
    path = tmp_path / name
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE agents(slug TEXT,display_name TEXT,is_active INTEGER,is_default INTEGER,tools_json TEXT)")
        db.executemany("INSERT INTO agents VALUES(?,?,?,?,?)", rows)
    monkeypatch.setenv("AGENTS_DB_PATH", str(path))
    monkeypatch.setattr(facade, "_agents", REAL_AGENTS)
    monkeypatch.setattr(facade, "_eligible_agents", REAL_ELIGIBLE)


def test_view_lists_every_agent_with_reason_and_suggests_default(settings, tmp_path, monkeypatch):
    _roster(tmp_path, monkeypatch,
            ("main", "Main", 1, 1, '["hangup_call","blind_transfer"]'),
            ("sales", "Sales", 1, 0, '["hangup_call"]'),
            ("old", None, 0, 0, '["hangup_call"]'),
            ("quiet", "Quiet", 1, 0, '["blind_transfer"]'))
    view = facade.view()
    assert view["agents"] == [
        {"slug": "main", "name": "Main", "eligible": True, "reason": None,
         "tools": ["blind_transfer", "hangup_call"], "is_default": True},
        {"slug": "sales", "name": "Sales", "eligible": True, "reason": None, "tools": ["hangup_call"], "is_default": False},
        {"slug": "old", "name": "old", "eligible": False, "reason": "Agent is not active.",
         "tools": ["hangup_call"], "is_default": False},
        {"slug": "quiet", "name": "Quiet", "eligible": False, "reason": "Agent has no hang-up tool.",
         "tools": ["blind_transfer"], "is_default": False},
    ]
    assert view["eligible_agents"] == [{"slug": "main", "name": "Main"}, {"slug": "sales", "name": "Sales"}]
    assert view["suggested_agent_slug"] == "main"


def test_suggestion_falls_back_to_first_eligible_or_none(settings, tmp_path, monkeypatch):
    _roster(tmp_path, monkeypatch,
            ("main", "Main", 1, 1, "[]"),
            ("sales", "Sales", 1, 0, '["hangup_call"]'))
    assert facade.view()["suggested_agent_slug"] == "sales"
    _roster(tmp_path, monkeypatch, ("main", "Main", 0, 1, '["hangup_call"]'), name="inactive.db")
    assert facade.view()["suggested_agent_slug"] is None


def test_saved_agent_suppresses_suggestion_and_save_rechecks_eligibility(settings, tmp_path, monkeypatch):
    _roster(tmp_path, monkeypatch,
            ("main", "Main", 1, 1, '["hangup_call"]'),
            ("quiet", "Quiet", 1, 0, "[]"))
    values = {key: facade.view()["settings"][key] for key in facade.SETTING_FIELDS}
    with pytest.raises(ValueError, match="eligible"):
        facade.configure({**values, "outbound_agent_slug": "quiet"}, {}, expected=1, actor=settings)
    saved = facade.configure({**values, "outbound_agent_slug": "main"}, {}, expected=1, actor=settings)
    assert saved["settings"]["outbound_agent_slug"] == "main"
    assert saved["suggested_agent_slug"] is None
