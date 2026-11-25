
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
    monkeypatch.setattr(knowledge, "import_readiness", lambda: {"status":"ready", "message":"Document import is ready."})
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


def test_pending_upload_accept_stores_original_and_one_revision(editor, monkeypatch):
    from services import knowledge_uploads as uploads
    from services.knowledge_convert import Conversion
    from unittest.mock import AsyncMock
    client, _, _, layout = editor
    preview = AsyncMock(return_value=Conversion("ok", "text", "Before review"))
    monkeypatch.setattr(uploads, "convert_open", preview)
    result = client.post("uploads", params={"filename":"Menu.txt"}, content=b"unconverted original")
    assert result.status_code == 201
    ident = result.json()["id"]
    assert client.get("uploads/"+ident).json()["markdown"] == "Before review"
    assert not vault.list_notes(data_dir=layout.root.parent)
    assert client.post("test-question", json={"question":"Before review","folders":["General"]}).json()["passages"] == []
    request = {"title":"Menu", "folder":"General", "source":"Printed menu", "effective":"2026-01-03",
               "text":"Approved citrus tea costs six dollars."}
    accepted = client.post(f"uploads/{ident}/accept", json=request)
    assert accepted.status_code == 200, accepted.text
    assert not (layout.pending/ident).exists()
    assert client.get(f"uploads/{ident}").status_code == 404
    assert client.get("notes/Menu.md").json()["source"] == "Printed menu"
    result = client.post("test-question", json={"question":"citrus tea","folders":["General"]}).json()
    assert result["passages"][0]["effective"] == "2026-01-03"
    assert any(p.read_bytes() == b"unconverted original" for p in (layout.vault/".originals").iterdir())
    retry = client.post(f"uploads/{ident}/accept", json=request)
    assert retry.status_code == 200 and retry.json()["revision"] == accepted.json()["revision"]
    assert client.post(f"uploads/{ident}/accept", json={**request, "text":"different"}).status_code == 409


def test_discard_refuse_and_expire_uploads(editor, monkeypatch):
    import os
    import time
    from services import knowledge_uploads as uploads
    from services.knowledge_convert import Conversion
    from unittest.mock import AsyncMock
    client, _, _, layout = editor
    monkeypatch.setattr(uploads, "convert_open", AsyncMock(return_value=Conversion("refused", refusal="Unreadable.")))
    assert client.post("uploads", params={"filename":"../../outside.md"}, content=b"text").status_code == 422
    ident = client.post("uploads", params={"filename":"scan.pdf"}, content=b"sample").json()["id"]
    assert client.post(f"uploads/{ident}/accept", json={"title":"Menu","folder":"General","text":"No"}).status_code == 422
    expired = client.post("uploads", params={"filename":"old.pdf"}, content=b"sample").json()["id"]
    then = time.time()-8*86400
    os.utime(layout.pending/expired,(then,then))
    uploads.expire()
    assert not (layout.pending/expired).exists() and (layout.pending/ident).is_dir()
    assert client.delete("uploads/"+ident).status_code == 204
    assert not any(layout.pending.iterdir())


def test_interrupted_accept_retry_preserves_later_deletion(editor, monkeypatch):
    from unittest.mock import AsyncMock
    from services import knowledge_uploads as uploads
    from services.knowledge_convert import Conversion
    client, _, _, layout = editor
    monkeypatch.setattr(uploads, "convert_open", AsyncMock(return_value=Conversion("ok","text","Tea")))
    ident = client.post("uploads", params={"filename":"Menu.txt"}, content=b"source").json()["id"]
    request = {"title":"Menu","text":"Tea"}
    publish = writes._publish
    def interrupt_receipt(directory, name, *args, **kwargs):
        if name == ident+".json":
            raise OSError("synthetic interrupted receipt")
        return publish(directory, name, *args, **kwargs)
    with monkeypatch.context() as scoped:
        scoped.setattr(writes, "_publish", interrupt_receipt)
        assert client.post(f"uploads/{ident}/accept", json=request).status_code == 503
    read = client.get("notes/Menu.md")
    assert read.status_code == 200
    original_rev = RevisionStore().last_committed("knowledge:Menu.md").rev
    assert client.delete("notes/Menu.md", headers={"If-Match":read.headers["etag"]}).status_code == 200
    retry = client.post(f"uploads/{ident}/accept", json=request)
    assert retry.status_code == 200 and retry.json()["revision"] == original_rev
    assert client.get("notes/Menu.md").status_code == 404


def test_note_title_rename_checks_version_and_inspector_uses_calibration(editor):
    from src.knowledge.search import MATCH_THRESHOLD, COMPANION_FLOOR
    client, _, _, _ = editor
    original = client.post("notes", json={"path":"Old.md","text":"| 2 | 3 |\n| 4 | 7 |"})
    read = client.get("notes/Old.md")
    assert read.json()["warnings"]
    assert client.patch("notes/Old.md", json={"new_path":"New.md"}).status_code == 428
    rename = client.patch("notes/Old.md", headers={"If-Match":original.headers["etag"]}, json={"new_path":"New.md"})
    assert rename.status_code == 200 and client.get("notes/Old.md").status_code == 404
    question = client.post("test-question", json={"question":"anything", "folders":["General"]}).json()
    assert question["match_threshold"] == MATCH_THRESHOLD
    assert question["companion_floor"] == COMPANION_FLOOR


def test_edited_original_receipt_cannot_supply_a_committed_result(editor, monkeypatch):
    import json
    from unittest.mock import AsyncMock
    from services import knowledge_uploads as uploads
    from services.knowledge_convert import Conversion
    client, _, _, layout = editor
    monkeypatch.setattr(uploads, "convert_open", AsyncMock(return_value=Conversion("ok","text","Tea")))
    ident = client.post("uploads", params={"filename":"Menu.txt"}, content=b"source").json()["id"]
    request = {"title":"Menu","text":"Tea"}
    client.post(f"uploads/{ident}/accept", json=request).raise_for_status()
    file = layout.vault/".originals"/(ident+".json")
    receipt = json.loads(file.read_bytes())
    receipt["result"] = {"revision":4242,"unexpected":"altered original receipt"}
    file.write_text(json.dumps(receipt))
    result = client.post(f"uploads/{ident}/accept", json=request)
    assert result.status_code == 409 and "altered original receipt" not in result.text


def test_agent_inspector_enforces_hosted_prompt_for_named_instance(editor, monkeypatch):
    from api import config
    client, _, _, _ = editor
    client.post("notes", json={"path":"Hours.md","text":"Synthetic kitchen opens at dawn."}).raise_for_status()
    agent = {"provider":"fixture-instance", "prompt":"  ", "tool_configs_json":'{"search_knowledge":{"folders":["General"]}}'}
    monkeypatch.setattr(config, "_read_merged_config_dict", lambda: {"providers":{"fixture-instance":{"type":"elevenlabs_agent"}}})
    monkeypatch.setattr(knowledge, "agent_snapshot", lambda slug: agent)
    query = {"question":"synthetic kitchen opens", "agent":"fixture"}
    result = client.post("test-question", json=query).json()
    assert result["status"] == "inactive" and result["reason"] == "hosted_prompt_required"
    assert not result["considered"] and not result["passages"]
    agent["prompt"] = "Local fixture persona"
    result = client.post("test-question", json=query).json()
    assert result["status"] == "ok" and result["passages"][0]["note"] == "Hours.md"
    agent["tool_configs_json"] = {"search_knowledge":{"folders":["General"],"invalid":True}}
    result = client.post("test-question", json=query).json()
    assert result["status"] == "inactive" and result["reason"] == "invalid_grant"


@pytest.mark.asyncio
async def test_connection_report_discloses_only_hosted_knowledge_count(monkeypatch):
    from api import config
    from services import connection_check
    from contextlib import contextmanager, closing
    from unittest.mock import AsyncMock
    import sqlite3
    import services.agent_writes
    @contextmanager
    def reader():
        with closing(sqlite3.connect(":memory:")) as db:
            db.row_factory = sqlite3.Row
            db.execute("CREATE TABLE agents(provider,prompt,tool_configs_json,is_active)")
            db.executemany("INSERT INTO agents VALUES(?,?,?,?)", [
                ("fixture-instance","", '{"search_knowledge":{"folders":["Private"]}}',1),
                ("fixture-instance","", '{}',1),
                ("fixture-instance","", '{"search_knowledge":{"folders":["Private"]}}',0),
            ])
            yield db
    monkeypatch.setattr(services.agent_writes, "_agent_reader", reader)
    monkeypatch.setattr(config, "_read_merged_config_dict", lambda: {"providers":{"fixture-instance":{"type":"elevenlabs_agent"}}})
    for name in ("_ari","_engine","_local_listener","_setup","_ports","_host"):
        monkeypatch.setattr(connection_check, name, AsyncMock(return_value={}))
    report = await connection_check.report()
    row = next(r for r in report.checks if r.id == "hosted_agent_knowledge")
    assert row.status == "warn" and "1 active Agent" in row.detail and "local prompt" in row.fix
    assert "Private" not in report.model_dump_json()


def test_editor_read_discards_result_if_vault_generation_changed(editor, monkeypatch):
    from services import knowledge_scan
    client, _, _, _ = editor
    sequence = iter(("old", "new"))
    monkeypatch.setattr(knowledge_scan, "_verify_vault", lambda *args: next(sequence))
    result = client.get("tree")
    assert result.status_code == 503
    assert "notes" not in result.json()


def test_import_readiness_refuses_before_staging_and_leaves_notes_available(editor, monkeypatch):
    from services import knowledge_import_check as probe
    from unittest.mock import AsyncMock
    client, app, viewer, layout = editor
    monkeypatch.setattr(knowledge, "import_readiness", lambda: {"status":"unavailable", "message":probe.UNAVAILABLE})
    stage = AsyncMock()
    monkeypatch.setattr(knowledge.uploads, "stage", stage)
    check = client.get("import-check")
    assert check.status_code == 200 and "Landlock" in check.json()["message"]
    refused = client.post("uploads", params={"filename":"plain.txt"}, content=b"ordinary text")
    assert refused.status_code == 503 and "New note" in refused.json()["detail"]
    stage.assert_not_awaited()
    assert client.post("notes", json={"path":"Manual.md", "text":"Manually pasted text"}).status_code == 201
    app.dependency_overrides[get_principal] = lambda: viewer
    assert client.get("import-check").status_code == 403


@pytest.mark.parametrize(("exc","next_step"), [
    (FileNotFoundError(), "Refresh Knowledge"), (FileExistsError(), "Choose another name"),
    (OSError(), "storage"), (writes.KnowledgeWriteUnavailable("offline"), "Recovery"),
])
def test_storage_failures_offer_an_operator_next_step(exc, next_step):
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as err:
        with knowledge.errors():
            raise exc
    assert next_step in err.value.detail and any(word in err.value.detail for word in ("Refresh", "Choose", "Open", "Ask"))


@pytest.mark.parametrize(("version","code"), [(None,428),("invalid",400)])
def test_import_note_version_failure_explains_how_to_retry(version, code):
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as err:
        knowledge.fingerprint(version)
    assert err.value.status_code == code and "Reopen" in err.value.detail
