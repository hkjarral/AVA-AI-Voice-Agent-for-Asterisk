"""Tests for config export sanitization — .env excluded by default."""
import io
import zipfile
import secrets
import logging
import time
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
import threading

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import auth
from agents_store import AgentsStore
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


def test_export_accepts_existing_sessions_without_jti(client, password):
    legacy = auth.jwt.encode({"sub": "operator", "exp": int(time.time()) + 600}, auth.SECRET_KEY, algorithm=auth.ALGORITHM)
    client.headers["Authorization"] = "Bearer " + legacy
    response = client.post("/api/config/export", json={"password": password})
    assert response.status_code == 200


@pytest.mark.parametrize("include_secrets", [False, True])
def test_export_snapshots_committed_wal_and_reports_actual_contents(client, password, tmp_path, monkeypatch, include_secrets):
    source = tmp_path / "agents # fixture?.db"
    monkeypatch.setenv("AGENTS_DB_PATH", str(source))
    original_directory = config_mod.tempfile.TemporaryDirectory
    directories = []
    def private_directory(*args, **kwargs):
        directory = original_directory(*args, dir=tmp_path, **kwargs)
        directories.append(Path(directory.name))
        assert stat.S_IMODE(Path(directory.name).stat().st_mode) == 0o700
        return directory
    monkeypatch.setattr(config_mod.tempfile, "TemporaryDirectory", private_directory)
    store = AgentsStore(str(source))
    try:
        store.conn.execute("PRAGMA wal_autocheckpoint=0")
        store.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        store.create(display_name="Export fixture", slug="export_fixture", provider="google_live", prompt="private prompt fixture")
        main_only = tmp_path / "main-only.db"
        shutil.copyfile(source, main_only)
        with sqlite3.connect(main_only) as conn:
            assert conn.execute("SELECT count(*) FROM agents").fetchone() == (0,)
        paths = [source, Path(str(source) + "-wal"), Path(str(source) + "-shm")]
        modes = {p: stat.S_IMODE(p.stat().st_mode) for p in paths}
        response = client.post(f"/api/config/export?include_secrets={str(include_secrets).lower()}", json={"password": password})
        assert response.status_code == 200
        assert response.headers["X-AVA-Agents-Snapshot"] == "included"
        archive = zipfile.ZipFile(io.BytesIO(response.content))
        manifest_text = archive.read("export_manifest.json").decode()
        manifest = json.loads(manifest_text)
        assert manifest["format_version"] == 1
        assert manifest["scope"] == "configuration"
        assert manifest["agents"] == {"status": "included", "archive_path": "operator/agents.db"}
        assert set(manifest["files"]) == set(archive.namelist())
        assert manifest["env"] == {"requested": include_secrets, "included": include_secrets}
        assert (".env" in archive.namelist()) is include_secrets
        assert "ai-agent.local.yaml" not in archive.namelist()
        included_line = next(line for line in archive.read("EXPORT_README.txt").decode().splitlines() if line.startswith("Included:"))
        assert "ai-agent.local.yaml" not in included_line
        assert str(tmp_path) not in manifest_text
        assert "private prompt fixture" not in manifest_text
        assert "sk-secret" not in manifest_text
        restored = tmp_path / "snapshot.db"
        restored.write_bytes(archive.read("operator/agents.db"))
        with sqlite3.connect(restored) as conn:
            assert conn.execute("SELECT slug, prompt FROM agents").fetchone() == ("export_fixture", "private prompt fixture")
            assert conn.execute("PRAGMA quick_check").fetchone() == ("ok",)
        assert {p: stat.S_IMODE(p.stat().st_mode) for p in paths} == modes
        assert directories and all(not directory.exists() for directory in directories)
    finally:
        store.close()


@pytest.mark.parametrize("missing_parent", [False, True])
def test_absent_database_has_explicit_manifest_header_and_matching_text(client, password, tmp_path, monkeypatch, missing_parent):
    source = tmp_path / "missing-parent" / "agents.db" if missing_parent else tmp_path / "agents.db"
    monkeypatch.setenv("AGENTS_DB_PATH", str(source))
    response = client.post("/api/config/export", json={"password": password})
    assert response.status_code == 200
    assert response.headers["X-AVA-Agents-Snapshot"] == "absent"
    archive = zipfile.ZipFile(io.BytesIO(response.content))
    manifest = json.loads(archive.read("export_manifest.json"))
    assert manifest["agents"] == {"status": "absent", "archive_path": None}
    assert "operator/agents.db" not in archive.namelist()
    for name in ("EXPORT_README.txt", "backup_info.txt"):
        text = archive.read(name).decode()
        assert "Agents snapshot: absent" in text
        assert "contains your agent configurations" not in text
    assert not source.exists()
    if missing_parent:
        assert not source.parent.exists()


@pytest.mark.parametrize("failure", ["corrupt", "empty", "wrong_schema", "directory", "dangling_symlink", "stat_denied", "connect", "backup", "integrity", "temporary_file", "timeout"])
def test_existing_database_failure_returns_no_archive_and_no_private_error_details(client, password, tmp_path, monkeypatch, caplog, failure):
    source = tmp_path / "agents.db"
    with sqlite3.connect(source) as conn:
        conn.execute("CREATE TABLE fixture (value)")
    sentinel = "private-path-and-secret-fixture"
    workspace = tmp_path / "snapshots"
    workspace.mkdir()
    created = []
    original_directory = config_mod.tempfile.TemporaryDirectory

    def temporary_directory(*args, **kwargs):
        directory = original_directory(*args, dir=workspace, **kwargs)
        created.append(Path(directory.name))
        assert stat.S_IMODE(Path(directory.name).stat().st_mode) == 0o700
        return directory

    monkeypatch.setattr(config_mod.tempfile, "TemporaryDirectory", temporary_directory)
    closes = []
    original_connect = sqlite3.connect

    class Connection(sqlite3.Connection):
        def backup(self, target, *args, **kwargs):
            target_path = target.execute("PRAGMA database_list").fetchone()[2]
            assert stat.S_IMODE(os.stat(target_path).st_mode) == 0o600
            if failure == "backup":
                raise sqlite3.OperationalError(sentinel)
            return super().backup(target, *args, **kwargs)

        def execute(self, query, *args, **kwargs):
            if failure == "integrity" and query == "PRAGMA quick_check":
                raise sqlite3.DatabaseError(sentinel)
            return super().execute(query, *args, **kwargs)

        def close(self):
            closes.append(self)
            super().close()

    def connect(*args, **kwargs):
        if failure == "connect":
            raise sqlite3.OperationalError(sentinel)
        return original_connect(*args, factory=Connection, **kwargs)

    monkeypatch.setattr(config_mod.sqlite3, "connect", connect)
    if failure == "corrupt":
        source.write_bytes(b"invalid sqlite fixture")
    elif failure == "empty":
        source.write_bytes(b"")
    elif failure == "directory":
        source.unlink()
        source.mkdir()
    elif failure == "dangling_symlink":
        source.unlink()
        source.symlink_to(tmp_path / "missing-target.db")
    elif failure == "stat_denied":
        original_stat = os.stat

        def deny(path, *args, **kwargs):
            if os.fspath(path) == str(source):
                raise PermissionError(sentinel)
            return original_stat(path, *args, **kwargs)

        monkeypatch.setattr(config_mod.os, "stat", deny)
    elif failure == "temporary_file":
        def denied_temp(*args, **kwargs):
            raise PermissionError(sentinel)
        monkeypatch.setattr(config_mod.tempfile, "NamedTemporaryFile", denied_temp)
    elif failure == "timeout":
        monkeypatch.setattr(config_mod, "_AGENTS_EXPORT_TIMEOUT_SECONDS", -1)
    with caplog.at_level(logging.INFO, logger=config_mod.__name__):
        response = client.post("/api/config/export?include_secrets=true", json={"password": password})
    assert response.status_code == 503
    assert response.headers["content-type"].startswith("application/json")
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["X-AVA-Agents-Snapshot"] == "failed"
    assert response.json()["detail"]["code"] == "agents_snapshot_failed"
    assert "config_export actor=" not in caplog.text
    for private in (sentinel, str(tmp_path), password, "sk-secret"):
        assert private not in response.text
        assert private not in caplog.text
    assert all(not directory.exists() for directory in created)
    assert not list(workspace.iterdir())
    if failure in ("backup", "integrity"):
        assert len(closes) == 2


def test_unreadable_database_is_failed_not_absent(client, password, tmp_path):
    if os.geteuid() == 0:
        pytest.skip("root can read owner-unreadable files")
    source = tmp_path / "agents.db"
    store = AgentsStore(str(source))
    store.close()
    source.chmod(0)
    try:
        response = client.post("/api/config/export", json={"password": password})
    finally:
        source.chmod(0o600)
    assert response.status_code == 503
    assert response.headers["X-AVA-Agents-Snapshot"] == "failed"


def test_archive_failure_does_not_expose_exception_or_return_partial_zip(client, password, monkeypatch, caplog):
    sentinel = "private archive error fixture"
    def denied(*args, **kwargs):
        raise PermissionError(sentinel)
    monkeypatch.setattr(zipfile.ZipFile, "write", denied)
    response = client.post("/api/config/export", json={"password": password})
    assert response.status_code == 500
    assert response.headers["content-type"].startswith("application/json")
    assert sentinel not in response.text
    assert sentinel not in caplog.text


def test_snapshot_is_cleaned_if_archive_fails_after_snapshot_preparation(client, password, tmp_path, monkeypatch):
    store = AgentsStore(str(tmp_path / "agents.db"))
    store.close()
    original_directory = config_mod.tempfile.TemporaryDirectory
    directories = []
    def private_directory(*args, **kwargs):
        directory = original_directory(*args, dir=tmp_path, **kwargs)
        directories.append(Path(directory.name))
        return directory
    monkeypatch.setattr(config_mod.tempfile, "TemporaryDirectory", private_directory)
    original_write = zipfile.ZipFile.write
    def fail_snapshot_member(self, filename, arcname=None, *args, **kwargs):
        if arcname == "operator/agents.db":
            raise PermissionError("private fixture must not be returned")
        return original_write(self, filename, arcname, *args, **kwargs)
    monkeypatch.setattr(zipfile.ZipFile, "write", fail_snapshot_member)
    response = client.post("/api/config/export", json={"password": password})
    assert response.status_code == 500
    assert "private fixture" not in response.text
    assert directories and all(not directory.exists() for directory in directories)


def test_export_worker_does_not_block_other_async_requests(client, password, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    original_snapshot = config_mod._snapshot_agents_for_export
    @contextmanager
    def slow_snapshot():
        entered.set()
        assert release.wait(5), "fixture worker was not released"
        with original_snapshot() as snapshot:
            yield snapshot
    monkeypatch.setattr(config_mod, "_snapshot_agents_for_export", slow_snapshot)
    @client.app.get("/export-probe")
    async def probe():
        return {"responsive": True}
    with client:
        with ThreadPoolExecutor(max_workers=2) as pool:
            exported = pool.submit(client.post, "/api/config/export", json={"password": password})
            try:
                assert entered.wait(3)
                response = pool.submit(client.get, "/export-probe").result(timeout=3)
                assert response.json() == {"responsive": True}
            finally:
                release.set()
            assert exported.result(timeout=3).status_code == 200


def test_manifest_export_still_round_trips_through_configuration_import(client, password, tmp_path):
    response = client.post("/api/config/export?include_secrets=true", json={"password": password})
    assert response.status_code == 200
    imported = client.post("/api/config/import", files={"file": ("backup.zip", response.content, "application/zip")})
    assert imported.status_code == 200
    assert (tmp_path / "ai-agent.local.yaml").read_text() == "contexts: {}\n"
    assert (tmp_path / ".env").read_text() == "OPENAI_API_KEY=sk-secret\n"
    assert not (tmp_path / "export_manifest.json").exists()
    assert not (tmp_path / "agents.db").exists()
