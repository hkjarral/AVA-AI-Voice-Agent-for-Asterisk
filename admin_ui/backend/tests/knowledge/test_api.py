
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
import pytest

from api import knowledge
from services import knowledge_recovery as recovery, knowledge_writes as writes
from services.principal import Principal, get_principal
from services.revisions import RevisionStore
from services.route_policy import enforce
from src.knowledge import vault


@pytest.fixture
def editor(tmp_path, monkeypatch):
    state = tmp_path / "private"
    state.mkdir(mode=0o700)
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(state))
    monkeypatch.setattr(writes, "_layout", lambda: vault.layout(data_dir=data))
    writes.ensure_layout()
    app = FastAPI(dependencies=[Depends(enforce)])
    app.include_router(knowledge.router, prefix="/api/knowledge")
    admin = Principal("user", "synthetic-admin", "operator", frozenset({"config.read"}), True)
    viewer = Principal("user", "synthetic-reader", "reader", frozenset({"config.read"}), False)
    app.dependency_overrides[get_principal] = lambda: admin
    with TestClient(app, base_url="http://testserver/api/knowledge/") as client:
        yield client, app, viewer, writes._layout()


def test_editor_writes_conditional_updates_and_exposes_conflict(editor):
    client, app, viewer, layout = editor
    assert client.post("folders", json={"name":"Menus"}).status_code == 201
    assert client.put("folder-order", json={"folders":["Menus","General"]}).status_code == 200
    resp = client.post("notes", json={"path":"Menus/Prices.md","text":"Original text"})
    assert resp.status_code == 201
    read = client.get("notes/Menus/Prices.md")
    assert read.json()["text"] == "Original text"
    etag = read.headers["etag"]
    assert client.put("notes/Menus/Prices.md", json={"text":"New text"}).status_code == 428
    changed = client.put("notes/Menus/Prices.md", headers={"If-Match":etag}, json={"text":"New text"})
    assert changed.status_code == 200
    stale = client.delete("notes/Menus/Prices.md", headers={"If-Match":etag})
    assert stale.status_code == 409
    assert stale.json()["detail"]["current_text"] == "New text"
    tree = client.get("tree").json()
    assert tree["folders"] == ["Menus","General"]
    assert [n["path"] for n in tree["notes"]] == ["Menus/Prices.md"]
    assert "New text" not in str(tree)
    revision = RevisionStore().get(changed.json()["revision"])
    assert (revision.actor_id, revision.actor_principal_id) == ("operator", "synthetic-admin")
    app.dependency_overrides[get_principal] = lambda: viewer
    assert client.get("notes/Menus/Prices.md").status_code == 200
    assert client.delete("notes/Menus/Prices.md", headers={"If-Match":changed.headers["etag"]}).status_code == 403


def test_recovered_copy_can_be_reviewed_after_note_removal(editor):
    client, app, viewer, layout = editor
    name, ident = recovery.staging_name("Old.md")
    (layout.vault / name).write_text("Outside edit")
    found = client.get("recovered", params={"path":"Old.md"}).json()
    assert found["copies"][0]["id"] == ident
    path = "recovered/" + ident
    read = client.get(path, params={"path":"Old.md"})
    assert read.json()["text"] == "Outside edit"
    assert client.delete(path, params={"path":"Old.md"}).status_code == 428
    assert client.delete(path, params={"path":"Old.md"}, headers={"If-Match":read.headers["etag"]}).status_code == 204
    assert not (layout.vault / name).exists()
    app.dependency_overrides[get_principal] = lambda: viewer
    assert client.get("recovered", params={"path":"Old.md"}).status_code == 403


def test_changed_vault_is_not_exposed_as_an_empty_tree(editor):
    client, _, _, layout = editor
    layout.vault.rename(layout.root/"original")
    layout.vault.mkdir()
    assert client.get("tree").status_code == 503
    assert client.post("notes", json={"path":"new.md","text":"replacement"}).status_code == 503
    assert not (layout.vault/"new.md").exists()


def test_restore_adoption_requires_exact_confirmation_and_admin(editor):
    client, app, viewer, layout = editor
    assert client.get("vault-adoption").json()["candidate"] is None
    layout.vault.rename(layout.root/"original")
    layout.vault.mkdir()
    leaf = layout.vault/"Restored.md"
    leaf.write_text("Recovered text")
    preview = client.get("vault-adoption").json()["candidate"]
    assert preview["note_count"] == 1 and "Recovered text" not in str(preview)
    leaf.write_text("Modified after review")
    assert client.post("vault-adoption", json={"proof":preview["proof"]}).status_code == 409
    proof = client.get("vault-adoption").json()["candidate"]["proof"]
    result = client.post("vault-adoption", json={"proof":proof})
    assert result.status_code == 200 and result.json()["revision"] > 0
    assert client.get("notes/Restored.md").json()["text"] == "Modified after review"
    app.dependency_overrides[get_principal] = lambda: viewer
    assert client.get("vault-adoption").status_code == 403
    assert client.post("vault-adoption", json={"proof":proof}).status_code == 403


def test_question_inspector_matches_folder_grant_and_keeps_pending_invisible(editor):
    client, app, viewer, layout = editor
    client.post("folders", json={"name":"Menus"}).raise_for_status()
    client.post("notes", json={"path":"Menus/Hours.md", "text":"Tuesday kitchen hours are nine until noon."}).raise_for_status()
    (layout.pending/"draft.md").write_text("Fluorite prices are seventy dollars.")
    app.dependency_overrides[get_principal] = lambda: viewer
    route = "test-question"
    found = client.post(route, json={"question":"Tuesday kitchen hours", "folders":["Menus"]})
    assert found.status_code == 200
    assert found.json()["status"] == "ok"
    assert found.json()["passages"][0]["note"] == "Menus/Hours.md"
    assert found.json()["considered"][0]["reason"] == "selected"
    absent = client.post(route, json={"question":"fluorite", "folders":["Menus"]})
    assert absent.json()["status"] == "no_match" and absent.json()["passages"] == []
    assert client.post(route, json={"question":"hours", "agent":"missing-agent","folders":["Menus"]}).status_code == 422
    assert client.post(route, json={"question":"hours", "agent":"missing-agent"}).status_code == 404
