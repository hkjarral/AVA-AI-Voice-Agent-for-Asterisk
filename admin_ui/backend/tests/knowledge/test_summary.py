"""GET /api/knowledge/summary (B5): card counts for the Knowledge page."""
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
import pytest

from api import knowledge
from services import knowledge_writes as writes
from services.principal import Principal, get_principal
from services.route_policy import enforce
from src.knowledge import vault


@pytest.fixture
def summary(tmp_path, monkeypatch):
    state = tmp_path / "private"
    state.mkdir(mode=0o700)
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(state))
    monkeypatch.setattr(writes, "_layout", lambda: vault.layout(data_dir=data))
    writes.ensure_layout()
    grants = {"rows": []}
    monkeypatch.setattr(knowledge, "_agent_grants", lambda: grants["rows"])
    app = FastAPI(dependencies=[Depends(enforce)])
    app.include_router(knowledge.router, prefix="/api/knowledge")
    admin = Principal("user", "synthetic-admin", "operator", frozenset({"config.read"}), True)
    app.dependency_overrides[get_principal] = lambda: admin
    with TestClient(app, base_url="http://testserver/api/knowledge/") as client:
        yield client, grants, writes._layout()


def test_empty_vault_reports_zero_counts_and_no_test_score(summary):
    client, _, _ = summary
    body = client.get("summary").json()
    assert body["notes"] == 0 and body["folders"] == 1 and body["imported_docs"] == 0
    assert body["index"] == {"status": "missing", "rebuilt_at": None, "chunks": 0}
    assert body["last_test"] is None
    assert body["used_by"] == {"agents": 0, "folders_in_scope": 0}


def test_notes_pending_then_ready_after_rebuild(summary):
    client, grants, layout = summary
    assert client.post("folders", json={"name": "Menus"}).status_code == 201
    assert client.post("notes", json={"path": "Menus/Prices.md", "text": "Soup costs four dollars."}).status_code == 201
    # A note saved outside AVA waits for the scanner: the index is pending.
    (layout.vault / "Hours.md").write_text("Open nine to five.")
    grants["rows"] = [["Menus"], ["Menus", "General"], ["Missing"]]
    pending = client.get("summary").json()
    assert pending["notes"] == 2 and pending["folders"] == 2
    assert pending["index"]["status"] in {"missing", "stale"}
    assert client.post("rebuild").status_code == 200
    ready = client.get("summary").json()
    assert ready["index"]["status"] == "ready"
    assert ready["index"]["rebuilt_at"] and ready["index"]["chunks"] >= 2
    assert ready["used_by"] == {"agents": 3, "folders_in_scope": 2}
    assert "Soup costs" not in str(ready)


def test_outside_edit_after_rebuild_is_stale(summary):
    client, _, layout = summary
    client.post("notes", json={"path": "Hours.md", "text": "Open nine to five."})
    client.post("rebuild")
    assert client.get("summary").json()["index"]["status"] == "ready"
    (layout.vault / "Late.md").write_text("Closed Sundays.")
    assert client.get("summary").json()["index"]["status"] == "stale"


def test_imported_document_receipts_are_counted(summary):
    client, _, layout = summary
    originals = layout.vault / ".originals"
    originals.mkdir(mode=0o700)
    (originals / "abc.json").write_text("{}")
    (originals / "abc.pdf").write_bytes(b"%PDF")
    assert client.get("summary").json()["imported_docs"] == 1


def test_unreadable_vault_nulls_counts_not_500(summary):
    client, _, layout = summary
    layout.vault.rename(layout.root / "original")
    layout.vault.mkdir()
    response = client.get("summary")
    assert response.status_code == 200
    body = response.json()
    assert body["notes"] is None and body["folders"] is None and body["imported_docs"] is None
    assert body["last_test"] is None
