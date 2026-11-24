"""Exercise backup recovery only against disposable operator paths."""
import os
from pathlib import Path
import subprocess
import sys

import pytest

import settings
from services import config_writers as writers
from services import env_writes
from services.config_actor import SYSTEM
from services.config_state import file_hash
from services.revisions import RevisionStore


@pytest.fixture
def files(monkeypatch, tmp_path):
    yaml, env = tmp_path / "local.yaml", tmp_path / ".env"
    monkeypatch.setattr(settings, "LOCAL_CONFIG_PATH", str(yaml))
    monkeypatch.setattr(settings, "CONFIG_PATH", str(tmp_path / "base.yaml"))
    monkeypatch.setattr(settings, "ENV_PATH", str(env))
    monkeypatch.setenv("AGENTS_DB_PATH", str(tmp_path / "agents.db"))
    yaml.write_text("voice: original\n")
    env.write_text("DEMO_PASSWORD=synthetic-before-value\n")
    return yaml, env


def interrupt(files, point):
    yaml, env = files
    code = """
import os, sys
import settings
from services import config_writers as writers, env_writes
from services.config_actor import SYSTEM
from services.revisions import RevisionStore
settings.LOCAL_CONFIG_PATH, settings.ENV_PATH, settings.CONFIG_PATH, point = sys.argv[1:]
if point == "before_env":
    env_writes._persist_env = lambda *_: os._exit(91)
elif point == "second_revision":
    original = RevisionStore.begin
    def begin(self, **kwargs):
        if kwargs["summary"] == "Backup imported" and kwargs["target"] == "env":
            os._exit(91)
        return original(self, **kwargs)
    RevisionStore.begin = begin
else:
    RevisionStore.finish_many = lambda *_args, **_kw: os._exit(91)
writers.import_backup("voice: imported\\n", "DEMO_PASSWORD=synthetic-after-value\\n", actor=SYSTEM)
"""
    runtime = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, sys.path))}
    result = subprocess.run([sys.executable, "-c", code, str(yaml), str(env), str(yaml.with_name("base.yaml")), point],
                            env=runtime, capture_output=True, timeout=20)
    assert result.returncode == 91


def imports():
    return [r for r in RevisionStore().list() if r.summary == "Backup imported"]


@pytest.mark.parametrize(("absent", "next_step"), [(True,"startup"), (False,"edit")])
def test_process_death_after_first_file_recovers_before_next_writer_or_startup(files, absent, next_step):
    yaml, env = files
    if absent:
        yaml.unlink()
    interrupt(files, "before_env")
    assert yaml.read_text() == "voice: imported\n"
    if next_step == "startup":
        writers.refresh_history(startup=True)
    else:
        env_writes.write_env_text("DEMO_PASSWORD=ordinary-edit\n", actor=SYSTEM, summary="Later edit")
    assert (not yaml.exists()) if absent else (yaml.read_text() == "voice: original\n")
    assert env.read_text() == ("DEMO_PASSWORD=synthetic-before-value\n" if absent else "DEMO_PASSWORD=ordinary-edit\n")
    rows = imports()
    assert len(rows) == 2 and {r.state for r in rows} == {"failed"}
    assert len({r.group_id for r in rows}) == 1


def test_death_after_verified_files_commits_the_group_before_later_edit(files):
    yaml, env = files
    interrupt(files, "complete")
    writers.refresh_history(startup=True)
    assert yaml.read_text() == "voice: imported\n" and env.read_text() == "DEMO_PASSWORD=synthetic-after-value\n"
    assert len(imports()) == 2 and all(r.state=="committed" for r in imports())


def test_incomplete_group_allocation_fails_every_existing_member(files):
    interrupt(files, "second_revision")
    writers.refresh_history(startup=True)
    row, = imports()
    assert row.state == "failed" and row.target == "yaml" and row.fail_reason == "unchanged"


def test_outside_edit_during_rollback_survives_and_only_fixed_target_statuses_escape(files, monkeypatch):
    yaml, env = files
    def external_edit(*_):
        yaml.write_text("voice: external\n")
        raise OSError("private exception material")
    monkeypatch.setattr(env_writes, "_persist_env", external_edit)
    with pytest.raises(OSError) as failure:
        writers.import_backup("voice: import\n", "DEMO_PASSWORD=synthetic-change\n", actor=SYSTEM)
    assert yaml.read_text() == "voice: external\n" and env.read_text() == "DEMO_PASSWORD=synthetic-before-value\n"
    assert "external change" in str(failure.value) and "private" not in str(failure.value)
    assert {r.target:r.fail_reason for r in imports()} == {"yaml":"external change", "env":"unchanged"}


def test_orphan_group_is_never_committed_one_target_at_a_time(files):
    yaml, env = files
    store = RevisionStore()
    group = "a"*32
    for key, raw in [("yaml",yaml.read_bytes()),("env",env.read_bytes())]:
        store.begin(target=key, actor=SYSTEM, summary="Backup imported", changes=[], inverse=[],
                    base_hash=file_hash(b"old"), new_hash=file_hash(raw), has_secret_change=False, group_id=group)
    assert store.reconcile_pending(lambda _:file_hash(yaml.read_bytes()), target="yaml") == []
    writers.refresh_history(startup=True)
    assert {r.state for r in imports()} == {"failed"}
    assert {r.fail_reason for r in imports()} == {"recovery evidence unavailable"}


def test_recovery_record_private_and_completed_when_history_temporarily_unavailable(files, monkeypatch):
    yaml, env = files
    interrupt(files, "before_env")
    recovered, = yaml.parent.glob(".backup-import-*.db")
    assert recovered.stat().st_mode & 0o777 == 0o600
    assert b"synthetic-before-value" in recovered.read_bytes()
    assert b"synthetic-before-value" not in Path(RevisionStore().path).read_bytes()
    def unavailable(*_args, **_kwargs):
        raise OSError("private diagnostic")
    with monkeypatch.context() as broken:
        broken.setattr(writers, "RevisionStore", unavailable)
        broken.setattr("services.revisions.RevisionStore", unavailable)
        writers.refresh_history(startup=True)
        assert yaml.read_text()=="voice: original\n"
        assert b"synthetic-before-value" not in recovered.read_bytes()
        assert not list(yaml.parent.glob(".backup-import-*.key"))
        env_writes.write_env_text("COLOR=manual\n", actor=SYSTEM, summary="Repair")
    writers.refresh_history(startup=True)
    assert env.read_text()=="COLOR=manual\n" and {r.state for r in imports()}=={"failed"}
    assert not recovered.exists()


def test_failed_restore_reports_its_target_retains_private_original_and_retries(files, monkeypatch):
    from services import backup_import
    yaml, env = files
    def fail(*_args):
        raise OSError("synthetic private source material")
    with monkeypatch.context() as broken:
        broken.setattr(env_writes, "_persist_env", fail)
        broken.setattr(backup_import, "_publish_if_absent", fail)
        with pytest.raises(OSError) as failure:
            writers.import_backup("voice: imported\n","DEMO_PASSWORD=replacement\n",actor=SYSTEM)
        assert "yaml restore failed" in str(failure.value) and "source material" not in str(failure.value)
    assert {r.target:r.fail_reason for r in imports()} == {"yaml":"restore failed","env":"unchanged"}
    assert any(yaml.parent.glob(".backup-import-*.db"))
    writers.refresh_history(startup=True)
    assert yaml.read_text()=="voice: original\n" and env.read_text()=="DEMO_PASSWORD=synthetic-before-value\n"
    assert not any(yaml.parent.glob(".backup-import-*.db"))


def test_an_outside_write_after_the_rollback_hash_check_is_never_overwritten(files, monkeypatch):
    from services import backup_import
    yaml, _ = files
    publish = backup_import._publish_if_absent
    def race(path, data, mode, stage):
        path.write_text("voice: competing writer\n")
        return publish(path, data, mode, stage)
    monkeypatch.setattr(backup_import, "_publish_if_absent", race)
    def fail(*args): raise OSError("fixed fixture")
    monkeypatch.setattr(env_writes, "_persist_env", fail)
    with pytest.raises(OSError, match="external change"):
        writers.import_backup("voice: imported\n","COLOR=imported\n",actor=SYSTEM)
    assert yaml.read_text()=="voice: competing writer\n"


def test_write_then_raise_removes_originally_absent_file(files, monkeypatch):
    yaml, env = files
    env.unlink()
    def fail_after_writing(path, text, backup):
        path.write_text(text)
        raise OSError("private detail")
    monkeypatch.setattr(env_writes, "_persist_env", fail_after_writing)
    with pytest.raises(OSError):
        writers.import_backup("voice: imported\n","COLOR=imported\n",actor=SYSTEM)
    assert not env.exists() and yaml.read_text()=="voice: original\n"


def test_standalone_recovery_database_has_no_guessable_digest_of_the_new_secret(files):
    import sqlite3
    yaml, _ = files
    interrupt(files, "before_env")
    db_path, = yaml.parent.glob(".backup-import-*.db")
    key_path, = yaml.parent.glob(".backup-import-*.key")
    assert key_path.stat().st_mode & 0o777 == 0o600
    with sqlite3.connect(db_path) as db:
        stored = db.execute("SELECT desired_hash FROM targets WHERE key='env'").fetchone()[0]
    assert stored != file_hash(b"DEMO_PASSWORD=synthetic-after-value\n")
    assert key_path.read_bytes() not in db_path.read_bytes()
    writers.refresh_history(startup=True)
    assert not list(yaml.parent.glob(".backup-import-*"))


def test_missing_recovery_key_preserves_live_files_and_allows_operator_repair(files):
    yaml, env = files
    interrupt(files, "before_env")
    key, = yaml.parent.glob(".backup-import-*.key")
    key.unlink()
    writers.refresh_history(startup=True)
    assert yaml.read_text() == "voice: imported\n"
    assert env.read_text() == "DEMO_PASSWORD=synthetic-before-value\n"
    assert {row.fail_reason for row in imports()} == {"recovery evidence unavailable"}
    writers.write_yaml("voice: manual repair\n", actor=SYSTEM, summary="Repair", keep_comments=False)
    assert yaml.read_text() == "voice: manual repair\n"


def test_process_death_mid_rollback_cleans_each_reserved_preimage_on_restart(files):
    yaml, env = files
    interrupt(files, "before_env")
    code = """
import os,sys
import settings
from services import config_writers as writers
settings.LOCAL_CONFIG_PATH, settings.ENV_PATH, settings.CONFIG_PATH = sys.argv[1:]
link = os.link
def stop_at_publish(source, destination, **kwargs):
    if str(source).endswith(".preimage") and str(destination) == settings.LOCAL_CONFIG_PATH:
        os._exit(92)
    return link(source, destination, **kwargs)
os.link = stop_at_publish
writers.refresh_history(startup=True)
"""
    runtime = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, sys.path))}
    result = subprocess.run([sys.executable, "-c", code, str(yaml), str(env), str(yaml.with_name("base.yaml"))],
                            env=runtime, capture_output=True, timeout=20)
    assert result.returncode==92
    assert list(yaml.parent.glob(".*.preimage"))
    writers.refresh_history(startup=True)
    assert yaml.read_text()=="voice: original\n"
    assert not list(yaml.parent.glob(".*.preimage")) and not list(yaml.parent.glob(".*.held"))
    assert not list(yaml.parent.glob(".backup-import-*"))


def fail_restore(files, monkeypatch):
    from services import backup_import
    def failed(*_):
        raise OSError("private-fixture-material")
    monkeypatch.setattr(env_writes, "_persist_env", failed)
    monkeypatch.setattr(backup_import, "_publish_if_absent", failed)
    with pytest.raises(backup_import.BackupImportError):
        writers.import_backup("voice: imported\n", "COLOR=imported\n", actor=SYSTEM)
    return imports()[0].group_id


def test_successful_automatic_retry_appends_a_single_separate_revision_even_after_crash(files, monkeypatch):
    with monkeypatch.context() as broken:
        group = fail_restore(files, broken)
    old = imports()
    original = RevisionStore.append_import_resolution
    class Interrupted(BaseException):
        pass
    def stop_after_commit(self, *args, **kwargs):
        original(self, *args, **kwargs)
        raise Interrupted
    with monkeypatch.context() as crash:
        crash.setattr(RevisionStore, "append_import_resolution", stop_after_commit)
        with pytest.raises(Interrupted):
            writers.refresh_history(startup=True)
    writers.refresh_history(startup=True)
    rows = RevisionStore().list(collapse_imports=True)
    resolved, = [r for r in rows if r.target == "import recovery"]
    assert resolved.group_id == group and resolved.actor_type == "system" and resolved.state == "committed"
    assert "yaml restored" in resolved.summary and "env unchanged" in resolved.summary
    assert sum(r.summary == "Backup imported" for r in rows) == 1
    assert imports() == old and not list(files[0].parent.glob(".backup-import-*"))


@pytest.mark.parametrize("named", [False, True])
def test_only_admin_can_accept_current_files_after_failed_restore_and_audit_must_be_durable(files, monkeypatch, named):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import auth
    from api import changes

    yaml, env = files
    monkeypatch.setattr(auth, "USERS_PATH", str(yaml.parent / "users.json"))
    auth.save_users({name: {"username": name, "hashed_password": "unused", "disabled": name == "disabled"}
                     for name in ("admin", "operator", "disabled")})
    app = FastAPI()
    app.include_router(changes.router, prefix="/api/changes")
    client = TestClient(app)
    from services.accounts import AccountStore
    account = AccountStore().create("recovery-lead", "fixture-password", "admin")
    viewer = AccountStore().create("auditor", "fixture-password", "viewer")
    def user(name):
        subject = (account if name == "admin" else viewer) if named else None
        claims = {"sub": "u:" + subject.id, "tv": subject.token_version} if subject else {"sub": name}
        client.headers["Authorization"] = "Bearer " + auth.create_access_token(claims)
    user("admin")
    assert not client.get("/api/changes").json().get("import_recovery")
    with monkeypatch.context() as broken:
        group = fail_restore(files, broken)
        url = f"/api/changes/import-recovery/{group}/accept"
        confirm = {"decision": "accept_current_files"}
        original_rows = imports()
        client.headers.clear()
        assert client.post(url, json=confirm).status_code == 401
        user("operator")
        assert client.post(url, json=confirm).status_code == 403
        assert not client.get("/api/changes").json().get("import_recovery")
        user("admin")
        page = client.get("/api/changes")
        assert page.status_code == 200
        assert page.json()["import_recovery"] == [{"group_id": group, "files": {"yaml": "missing", "env": "original contents"}}]
        assert client.post(url, json={}).status_code == 422
        invalid = client.post(url, json={"decision": "private-invalid-decision"})
        assert invalid.status_code == 422 and "private-invalid-decision" not in invalid.text
        assert client.post(url.replace(group, "a"*32), json=confirm).status_code == 409
        env.write_text("DEMO_PASSWORD=external-private-fixture\n")
        def unavailable(*args, **kwargs):
            raise OSError("private-history-error")
        with monkeypatch.context() as down:
            down.setattr(RevisionStore, "append_import_resolution", unavailable)
            refused = client.post(url, json=confirm)
            assert refused.status_code == 503 and "private" not in refused.text
            with pytest.raises(OSError):
                writers.write_yaml("voice: bypass\n", actor=SYSTEM, summary="Blocked", keep_comments=False)
        reply = client.post(url, json=confirm)
        assert reply.status_code == 200 and client.post(url, json=confirm).json() == reply.json()
        assert not yaml.exists() and env.read_text() == "DEMO_PASSWORD=external-private-fixture\n"
    accepted = RevisionStore().get(reply.json()["rev"])
    assert accepted.group_id == group and accepted.actor_id == (account.username if named else "admin") and accepted.actor_type == "user"
    assert "env changed outside import" in accepted.summary and "yaml missing" in accepted.summary
    assert imports() == original_rows
    assert "private-fixture" not in str(accepted) and not list(yaml.parent.glob(".*.held"))
    assert not list(yaml.parent.glob(".backup-import-*"))
    assert not client.get("/api/changes").json().get("import_recovery")
    writers.write_yaml("voice: deliberate repair\n", actor=SYSTEM, summary="Repair", keep_comments=False)
    assert yaml.read_text() == "voice: deliberate repair\n"


def test_accepted_recovery_after_audit_crash_preserves_newer_files_and_does_not_duplicate_receipt(files, monkeypatch):
    from services import backup_import
    from services.revisions import Actor
    yaml, env = files
    with monkeypatch.context() as broken:
        group = fail_restore(files, broken)
    store = RevisionStore()
    actor = Actor("admin", "user")
    original = RevisionStore.append_import_resolution
    class Interrupted(BaseException):
        pass
    def stop(self, *args, **kwargs):
        original(self, *args, **kwargs)
        raise Interrupted
    with monkeypatch.context() as crash:
        crash.setattr(RevisionStore, "append_import_resolution", stop)
        with pytest.raises(Interrupted):
            backup_import.accept_current_files(store, group, actor)
    yaml.write_text("voice: later outside repair\n")
    writers.refresh_history(startup=True)
    assert yaml.read_text() == "voice: later outside repair\n"
    assert env.read_text() == "DEMO_PASSWORD=synthetic-before-value\n"
    outcome, = [r for r in store.list() if r.target == "import recovery"]
    assert outcome.actor_id == actor.id and "yaml missing" in outcome.summary
    assert backup_import.accept_current_files(store, group, actor) == outcome.rev
    assert not list(yaml.parent.glob(".backup-import-*"))


def test_audited_acceptance_allows_later_edit_when_private_staging_cleanup_remains_unwritable(files, monkeypatch):
    from services import backup_import
    from services.revisions import Actor
    yaml, env = files
    with monkeypatch.context() as broken:
        group = fail_restore(files, broken)
    store = RevisionStore()
    def unavailable(*_):
        raise PermissionError
    with monkeypatch.context() as broken:
        broken.setattr(backup_import, "_discard_accepted_staging", unavailable)
        rev = backup_import.accept_current_files(store, group, Actor("admin", "user"))
        assert not backup_import.unresolved_imports(store.path)
        writers.write_yaml("voice: outside repair\n", actor=SYSTEM, summary="Repair", keep_comments=False)
        manifest, = yaml.parent.glob(".backup-import-*.db")
        assert b"synthetic-before-value" not in manifest.read_bytes()
    writers.refresh_history(startup=True)
    assert yaml.read_text() == "voice: outside repair\n" and store.import_resolution(group).rev == rev
    assert env.read_text() == "DEMO_PASSWORD=synthetic-before-value\n"
    assert not list(yaml.parent.glob(".backup-import-*")) and not list(yaml.parent.glob(".*.held"))
