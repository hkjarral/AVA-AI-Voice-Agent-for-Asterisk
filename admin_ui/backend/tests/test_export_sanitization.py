"""Tests for config export sanitization — .env excluded by default."""
import io
import zipfile
import secrets
import logging
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import auth
from api import config as config_mod


@pytest.fixture
def password():
    return secrets.token_urlsafe()


@pytest.fixture
def client(tmp_path, monkeypatch, password):
    monkeypatch.setattr(auth, "_export_throttle", auth.LoginThrottle())
    monkeypatch.setattr(auth, "_address_throttle", auth.LoginThrottle(max_failures=30))
    user = auth.UserInDB(username="operator", hashed_password=auth.get_password_hash(password))
    monkeypatch.setenv("AGENTS_DB_PATH", str(tmp_path / "agents.db"))
    (tmp_path / "ai-agent.yaml").write_text("contexts: {}\n")
    (tmp_path / ".env").write_text("OPENAI_API_KEY=sk-secret\n")
    monkeypatch.setattr(config_mod.settings, "CONFIG_PATH", str(tmp_path / "ai-agent.yaml"))
    monkeypatch.setattr(config_mod.settings, "LOCAL_CONFIG_PATH", str(tmp_path / "ai-agent.local.yaml"))
    monkeypatch.setattr(config_mod.settings, "ENV_PATH", str(tmp_path / ".env"))
    app = FastAPI()
    app.include_router(config_mod.router, prefix="/api/config")
    monkeypatch.setattr(auth, "USERS_PATH", str(tmp_path / "users.json"))
    auth.save_users({user.username: user.model_dump()})
    client = TestClient(app)
    client.headers["Authorization"] = "Bearer " + auth.create_access_token({"sub": user.username})
    return client


def _zip_names(resp):
    return set(zipfile.ZipFile(io.BytesIO(resp.content)).namelist())


def test_export_excludes_env_by_default(client, password):
    resp = client.post("/api/config/export", json={"password": password})
    assert resp.status_code == 200
    names = _zip_names(resp)
    assert ".env" not in names
    assert "EXPORT_README.txt" in names


def test_export_includes_env_only_with_flag(client, password):
    resp = client.post("/api/config/export?include_secrets=true", json={"password": password})
    assert resp.status_code == 200
    names = _zip_names(resp)
    assert ".env" in names
    assert "EXPORT_README.txt" in names


def test_export_readme_mentions_secrets_warning_when_included(client, password):
    resp = client.post("/api/config/export?include_secrets=true", json={"password": password})
    assert resp.status_code == 200
    zf = zipfile.ZipFile(io.BytesIO(resp.content))
    readme = zf.read("EXPORT_README.txt").decode()
    assert "API KEYS" in readme or "SECRETS" in readme or "credentials" in readme.lower()


def test_export_readme_mentions_excluded_by_default(client, password):
    resp = client.post("/api/config/export", json={"password": password})
    assert resp.status_code == 200
    zf = zipfile.ZipFile(io.BytesIO(resp.content))
    readme = zf.read("EXPORT_README.txt").decode()
    assert "Excluded by default" in readme or "excluded" in readme.lower()


def test_export_backup_info_still_present(client, password):
    resp = client.post("/api/config/export", json={"password": password})
    assert resp.status_code == 200
    assert "backup_info.txt" in _zip_names(resp)


def test_export_yaml_config_present(client, password):
    resp = client.post("/api/config/export", json={"password": password})
    assert resp.status_code == 200
    assert "ai-agent.yaml" in _zip_names(resp)


def test_export_include_secrets_no_env_file(client, password, tmp_path):
    """include_secrets=true when .env does not exist: .env must NOT appear in the zip
    and the README 'Included:' line must NOT mention .env."""
    (tmp_path / ".env").unlink()
    resp = client.post("/api/config/export?include_secrets=true", json={"password": password})
    assert resp.status_code == 200
    zf = zipfile.ZipFile(io.BytesIO(resp.content))
    names = set(zf.namelist())
    assert ".env" not in names, ".env must not appear when it does not exist on disk"
    readme = zf.read("EXPORT_README.txt").decode()
    included_line = next((line_text for line_text in readme.splitlines() if line_text.startswith("Included:")), "")
    assert ".env" not in included_line, "README 'Included:' line must not mention .env when file is absent"

def test_export_rejects_get_even_with_credentials(client, password):
    response = client.get("/api/config/export?include_secrets=true")
    assert response.status_code == 405
    assert "POST" in response.headers["allow"]


def test_wrong_password_returns_no_archive_or_audit_entry(client, caplog):
    with caplog.at_level(logging.INFO, logger=config_mod.__name__):
        response = client.post("/api/config/export", json={"password": secrets.token_urlsafe()})
    assert response.status_code == 401
    assert response.headers["X-AVA-Reauthentication"] == "required"
    assert response.headers["content-type"].startswith("application/json")
    assert "config_export actor=" not in caplog.text


def test_success_logs_only_the_actor(client, password, caplog):
    with caplog.at_level(logging.INFO, logger=config_mod.__name__):
        response = client.post("/api/config/export", json={"password": password})
    assert response.status_code == 200
    events = [r.getMessage() for r in caplog.records if r.name == config_mod.__name__]
    assert events.count("config_export actor=operator") == 1
    assert password not in caplog.text
    assert response.headers["cache-control"] == "no-store"

def test_export_audit_encodes_actor_as_one_field(client, password, caplog):
    users = auth.load_users()
    name = "ops team\nbackup"
    users[name] = {**users["operator"], "username": name}
    auth.save_users(users)
    client.headers["Authorization"] = "Bearer " + auth.create_access_token({"sub": name})
    with caplog.at_level(logging.INFO, logger=config_mod.__name__):
        response = client.post("/api/config/export", json={"password": password})
    assert response.status_code == 200
    assert r"config_export actor=ops team\nbackup" in [record.getMessage() for record in caplog.records]

def test_repeated_failed_reauthentication_respects_session_limit(client, password):
    for _ in range(5):
        assert client.post("/api/config/export", json={"password": secrets.token_urlsafe()}).status_code == 401
    blocked = client.post("/api/config/export", json={"password": password})
    assert blocked.status_code == 429
    assert int(blocked.headers["retry-after"]) > 0

def test_export_sessions_have_independent_password_budgets(client, password):
    second = auth.create_access_token({"sub": "operator"})
    for _ in range(5):
        assert client.post("/api/config/export", json={"password": secrets.token_urlsafe()}).status_code == 401
    assert client.post("/api/config/export", json={"password": password}).status_code == 429
    response = client.post("/api/config/export", json={"password": password}, headers={"Authorization": "Bearer " + second})
    assert response.status_code == 200


def test_backup_export_journals_only_actor_and_event(client, password):
    from services.revisions import RevisionStore
    assert client.post("/api/config/export", json={"password": password}).status_code == 200
    row, = RevisionStore().list()
    assert (row.state, row.summary, row.actor_id, row.changes) == ("committed", "Backup exported", "operator", [])


def test_backup_import_routes_each_file_through_the_revision_writer(client):
    from services.revisions import RevisionStore
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr("ai-agent.local.yaml", "voice: fresh\n")
        archive.writestr(".env", "OPENAI_API_KEY=fixture-new-key\n")
    response = client.post("/api/config/import", files={"file": ("backup.zip", data.getvalue(), "application/zip")})
    assert response.status_code == 200
    rows = RevisionStore().list()
    assert [(r.target,r.summary,r.state) for r in rows] == [
        ("env","Backup imported","committed"), ("yaml","Backup imported","committed")]
    assert rows[0].has_secret_change

def test_export_accepts_existing_sessions_without_jti(client, password):
    legacy = auth.jwt.encode({"sub": "operator", "exp": int(time.time()) + 600}, auth.SECRET_KEY, algorithm=auth.ALGORITHM)
    client.headers["Authorization"] = "Bearer " + legacy
    response = client.post("/api/config/export", json={"password": password})
    assert response.status_code == 200


def test_private_pbx_preimages_never_enter_an_export_even_if_a_config_path_points_there(client, password, tmp_path, monkeypatch):
    state = tmp_path/"private"
    state.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR",str(state))
    preimage = state/"pbx-setup"/("a"*32)/"dialplan.before"
    preimage.parent.mkdir(parents=True)
    preimage.write_text("private fixture PBX preimage text")
    (tmp_path/"ai-agent.yaml").unlink()
    (tmp_path/"ai-agent.yaml").symlink_to(preimage)
    result = client.post("/api/config/export",json={"password":password})
    assert result.status_code == 409
    assert "private fixture" not in result.text


@pytest.fixture
def knowledge_backup(tmp_path, monkeypatch):
    from services import knowledge_writes as writes
    from src.knowledge import vault, mount
    data = tmp_path/"data"
    data.mkdir()
    location = vault.layout(data_dir=data)
    monkeypatch.setattr(writes,"_layout",lambda:location)
    mountfile=tmp_path/"mountinfo"
    mountfile.write_text(f"51 1 8:8 /fixture {data} rw,relatime - ext4 /fixture rw\n")
    monkeypatch.setattr(mount,"MOUNTINFO",mountfile)
    writes.ensure_layout()
    (location.vault/"Retail").mkdir()
    (location.vault/"Retail"/"Price.md").write_bytes(b"---\nsource: Counter\n---\nPrivate price: 47.\n")
    location.folder_order.write_text('["Retail"]')
    for directory in (location.vault/".originals",location.history,location.pending):
        directory.mkdir(exist_ok=True)
        (directory/"Excluded.md").write_text("UNRECOVERED_PRIVATE_ORIGINAL")
    (location.vault/"Shortcut.md").symlink_to(location.pending/"Excluded.md")
    return location


@pytest.mark.parametrize("credentials", [False, True])
def test_confidential_backup_contains_only_canonical_notes_and_order(client, password, knowledge_backup, credentials):
    response = client.post("/api/config/export",params={"include_secrets":credentials},json={"password":password})
    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        names = {name for name in archive.namelist() if name.startswith("knowledge/")}
        assert names == {"knowledge/vault/Retail/Price.md", "knowledge/folders.json"}
        assert archive.read("knowledge/vault/Retail/Price.md") == (knowledge_backup.vault/"Retail"/"Price.md").read_bytes()
        import json
        assert json.loads(archive.read("knowledge/folders.json")) == ["Retail"]
        assert b"confidential" in archive.read("EXPORT_README.txt").lower()
        assert all(b"UNRECOVERED_PRIVATE_ORIGINAL" not in archive.read(n) for n in archive.namelist())


def test_backup_refuses_a_substituted_knowledge_folder(client, password, knowledge_backup):
    knowledge_backup.vault.rename(knowledge_backup.root/"detached")
    knowledge_backup.vault.mkdir()
    (knowledge_backup.vault/"Unrelated.md").write_text("private replacement")
    response=client.post("/api/config/export",json={"password":password})
    assert response.status_code == 409 and "private replacement" not in response.text


def test_knowledge_backup_limits_fail_the_whole_export(client,password,knowledge_backup,monkeypatch):
    from services import knowledge_backup as backup
    for attr in ("MAX_NOTES","MAX_BYTES"):
        with monkeypatch.context() as patch:
            patch.setattr(backup,attr,0)
            response=client.post("/api/config/export",json={"password":password})
            assert response.status_code == 413 and "Price.md" not in response.text


def test_password_refusal_reads_no_knowledge_files(client, password, knowledge_backup, monkeypatch):
    from services import knowledge_backup as backup
    seen=[]
    read=backup.add_snapshot
    def observed(archive):
        seen.append(True)
        return read(archive)
    monkeypatch.setattr(backup,"add_snapshot",observed)
    assert client.post("/api/config/export",json={"password":"wrong-fixture"}).status_code==401
    assert not seen
    assert client.post("/api/config/export",json={"password":password}).status_code==200
    assert seen==[True]


def test_preflight_counts_disk_bytes_without_reading_note_bodies(client,knowledge_backup,monkeypatch):
    from services import knowledge_writes as writes
    def unreadable(*_a,**_kw):
        pytest.fail("A backup size preview must only examine filesystem metadata")
    monkeypatch.setattr(writes,"_bytes_at",unreadable)
    result=client.get("/api/config/export/knowledge-summary")
    assert result.status_code==200
    summary=result.json()
    assert summary["note_count"]==1 and summary["total_bytes"]==(
        (knowledge_backup.vault/"Retail"/"Price.md").stat().st_size+knowledge_backup.folder_order.stat().st_size)
    assert summary["over_limit"] is False and "Retail" not in result.text


def test_oversize_knowledge_can_be_explicitly_omitted_without_touching_vault(client,password,knowledge_backup,monkeypatch):
    from services import knowledge_backup as backup
    monkeypatch.setattr(backup,"MAX_BYTES",3)
    summary=client.get("/api/config/export/knowledge-summary").json()
    assert summary["over_limit"] and summary["max_bytes"]==3
    response=client.post("/api/config/export?include_knowledge=false",json={"password":password})
    assert response.status_code==200
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert not any(n.startswith("knowledge/") for n in archive.namelist())
        assert b"excluded by request" in archive.read("EXPORT_README.txt").lower()


def test_config_restore_never_installs_knowledge_and_returns_recovery_link(client,knowledge_backup):
    data=io.BytesIO()
    note=knowledge_backup.vault/"Retail"/"Price.md"
    before=note.read_bytes()
    marker=(knowledge_backup.vault/".ava-vault-id").read_bytes()
    with zipfile.ZipFile(data,"w") as archive:
        archive.writestr("ai-agent.local.yaml","contexts: {}\n")
        archive.writestr("knowledge/vault/Retail/Price.md","a replacement note")
        archive.writestr("knowledge/folders.json",'["Other"]')
    response=client.post("/api/config/import",files={"file":("config.zip", data.getvalue(),"application/zip")})
    assert response.status_code==200
    assert response.json()["knowledge_recovery"]=="/knowledge#restore"
    assert "preserved" in response.json()["message"].lower()
    assert note.read_bytes()==before and (knowledge_backup.vault/".ava-vault-id").read_bytes()==marker
    assert knowledge_backup.folder_order.read_text()=='["Retail"]'


def test_documented_host_extraction_roundtrips_the_confidential_snapshot(client,password,knowledge_backup,tmp_path):
    import pathlib
    import subprocess
    import sys
    guide=(pathlib.Path(__file__).resolve().parents[2]/"frontend/src/content/knowledge-restore.md").read_text()
    code=guide.split('<<\'PY\'\n',1)[1].split('\nPY\n',1)[0]
    target=tmp_path/"fresh-directory"
    target.mkdir(mode=0o700)
    download=client.post("/api/config/export",json={"password":password})
    archive=tmp_path/"backup.zip"
    archive.write_bytes(download.content)
    command=[sys.executable,"-",str(archive),str(target)]
    result=subprocess.run(command,input=code,text=True,capture_output=True)
    assert result.returncode==0,result.stderr
    assert (target/"knowledge/vault/Retail/Price.md").read_bytes()==(knowledge_backup.vault/"Retail/Price.md").read_bytes()
    assert (target/"knowledge/folders.json").read_bytes()==knowledge_backup.folder_order.read_bytes()
    assert not (target/"knowledge/vault/.ava-vault-id").exists()
    assert subprocess.run(command,input=code,text=True,capture_output=True).returncode!=0


def test_operator_knowledge_procedures_match_the_text_packaged_in_admin():
    from pathlib import Path
    root = Path(__file__).resolve().parents[3]
    for filename in ("knowledge-upload.md", "knowledge-restore.md", "elevenlabs-knowledge.md"):
        assert (root / "docs" / filename).read_bytes() == (root / "admin_ui/frontend/src/content" / filename).read_bytes()


def test_confidential_export_carries_the_local_whatsapp_credentials_only_on_request(client, password, tmp_path, monkeypatch):
    import os

    state = tmp_path / "project" / "data" / "whatsapp"
    state.mkdir(parents=True, mode=0o700)
    monkeypatch.setenv("PROJECT_ROOT", str(tmp_path / "project"))
    for name, text in (("evolution.env", "AUTHENTICATION_API_KEY=fixture\n"), ("postgres.env", "POSTGRES_PASSWORD=fixture\n"),
                       ("ava.key", "ab" * 32 + "\n"), ("notes.txt", "not a credential\n")):
        (state / name).write_text(text)
        (state / name).chmod(0o600)
    (tmp_path / "outside.key").write_text("outside\n")
    os.symlink(tmp_path / "outside.key", state / "linked.key")

    plain = client.post("/api/config/export", json={"password": password})
    assert not any(name.startswith("whatsapp/") for name in _zip_names(plain))
    assert "whatsapp" not in zipfile.ZipFile(io.BytesIO(plain.content)).read("EXPORT_README.txt").decode()

    resp = client.post("/api/config/export?include_secrets=true", json={"password": password})
    assert resp.status_code == 200
    archive = zipfile.ZipFile(io.BytesIO(resp.content))
    assert {n for n in archive.namelist() if n.startswith("whatsapp/")} == {
        "whatsapp/ava.key", "whatsapp/evolution.env", "whatsapp/postgres.env"}
    assert archive.read("whatsapp/ava.key").decode() == "ab" * 32 + "\n"
    assert "data/whatsapp" in archive.read("EXPORT_README.txt").decode()
