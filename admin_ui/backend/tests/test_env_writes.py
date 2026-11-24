from concurrent.futures import ThreadPoolExecutor
from secrets import token_hex

from dotenv import dotenv_values
import pytest

import settings
from services.config_actor import Actor, actor_scope
from services.revisions import RevisionStore

EDITOR = Actor("fixture", "user")


@pytest.fixture
def env(tmp_path, monkeypatch):
    path = tmp_path / ".env"
    monkeypatch.setattr(settings, "ENV_PATH", str(path))
    monkeypatch.setattr(settings, "CONFIG_PATH", str(tmp_path / "base.yaml"))
    monkeypatch.setattr(settings, "LOCAL_CONFIG_PATH", str(tmp_path / "local.yaml"))
    monkeypatch.setenv("AGENTS_DB_PATH", str(tmp_path / "agents.db"))
    return path


def test_env_patch_preserves_comments_deletes_complete_bindings_and_records_only_redaction(env):
    from services.env_writes import write_env

    old = token_hex()
    new = token_hex()
    env.write_text(f'# keep\nexport SERVICE_TOKEN="{old}\ncontinued"\nSERVICE_TOKEN={old}\nPUBLIC="two words"\n')
    rev = write_env({"SERVICE_TOKEN": new, "PUBLIC": "two words"}, actor=EDITOR, summary="Update credentials")
    row, = RevisionStore().list()
    assert row.rev == rev and row.state == "committed" and row.actor_id == EDITOR.id and row.has_secret_change
    assert row.changes == [{"path": "SERVICE_TOKEN", "before": {"secret": True}, "after": {"secret": True}}]
    assert old not in repr(row) and new not in repr(row)
    assert env.read_text() == f'# keep\nSERVICE_TOKEN={new}\nPUBLIC="two words"\n'
    assert write_env({"SERVICE_TOKEN": new}, actor=EDITOR, summary="Unchanged") == rev
    assert len(RevisionStore().list()) == 1
    write_env({"SERVICE_TOKEN": None}, actor=EDITOR, summary="Delete credential")
    assert dotenv_values(env) == {"PUBLIC": "two words"}


def test_concurrent_env_patches_keep_both_edits(env):
    from services.env_writes import write_env

    with ThreadPoolExecutor(2) as pool:
        revisions = list(pool.map(lambda key: write_env({key: "set"}, actor=EDITOR, summary="Update a flag"), ("FEATURE_A", "FEATURE_B")))
    assert len(set(revisions)) == 2
    assert dotenv_values(env) == {"FEATURE_A": "set", "FEATURE_B": "set"}


def test_env_write_failure_leaves_original_and_failed_revision(env, monkeypatch):
    from services import env_writes

    env.write_text("PUBLIC=before\n")
    def fail(*args, **kwargs):
        raise OSError("fixture")
    monkeypatch.setattr(env_writes, "atomic_write_text", fail)
    with pytest.raises(OSError):
        env_writes.write_env({"PUBLIC": "after"}, actor=EDITOR, summary="Update a flag")
    assert env.read_text() == "PUBLIC=before\n"
    assert RevisionStore().list()[0].state == "failed"


def test_env_api_and_existing_local_writer_share_journal_without_noop_backups(env, monkeypatch):
    from api import config, local_ai

    env.write_text("PUBLIC=old\n")
    monkeypatch.setattr(config, "_running_container_names", lambda: set())
    with actor_scope(EDITOR):
        via_api = config._update_env_locked({"PUBLIC": "new"})
        local_ai._update_env_file(str(env), {"SECOND": "two words"})
        same = config._update_env_locked({"PUBLIC": "new"})
    assert via_api["changed_keys"] == ["PUBLIC"] and same["changed_keys"] == []
    assert len(list(env.parent.glob(".env.bak.*"))) == 1
    rows = RevisionStore().list()
    assert [(r.actor_id, r.changes[0]["path"]) for r in rows] == [(EDITOR.id, "SECOND"), (EDITOR.id, "PUBLIC")]
    assert dotenv_values(env)["SECOND"] == "two words"


@pytest.mark.parametrize("concurrent", [True, False])
def test_failed_rebuild_journals_rollback_without_reverting_later_edits(env, monkeypatch, concurrent):
    from api import rebuild_jobs
    from services.env_writes import write_env

    backend = next(iter(rebuild_jobs.BACKEND_BUILD_ARGS))
    key = rebuild_jobs.BACKEND_BUILD_ARGS[backend]
    monkeypatch.setattr(rebuild_jobs, "PROJECT_ROOT", str(env.parent))
    for name in ("_job_set_progress", "_job_output", "_job_finish"):
        monkeypatch.setattr(rebuild_jobs, name, lambda *args, **kwargs: None)
    def build(_):
        if concurrent:
            write_env({"ANOTHER_FEATURE": "set"}, actor=EDITOR, summary="Concurrent edit")
        return False
    monkeypatch.setattr(rebuild_jobs, "_run_docker_build", build)
    monkeypatch.setattr(rebuild_jobs, "_run_docker_up", lambda _: True)
    with actor_scope(EDITOR):
        rebuild_jobs._rebuild_worker("fixture-job", backend)
    assert env.exists() == concurrent
    assert dotenv_values(env) == ({"ANOTHER_FEATURE": "set"} if concurrent else {})
    rows = RevisionStore().list()
    assert rows[0].state == "committed" and rows[0].changes[0]["path"] == key
    assert all(row.actor_id == EDITOR.id for row in rows)


def test_raw_env_import_keeps_one_private_backup_and_original_bytes(env):
    from services.env_writes import write_env_text

    original = b"FLAG=old\r\n# imported text\r\n"
    env.write_bytes(original)
    updated = "# new text\nFLAG=new\n"
    revision = write_env_text(updated, path=env, actor=EDITOR, summary="Backup imported")
    assert write_env_text(updated, path=env, actor=EDITOR, summary="Backup imported") == revision
    backup, = env.parent.glob(".env.bak.*")
    assert backup.read_bytes() == original and backup.stat().st_mode & 0o077 == 0
    assert env.read_bytes() == updated.encode()


def test_env_write_failure_removes_partial_private_file(env, monkeypatch):
    from services import fs
    from services.env_writes import write_env

    env.write_text("PUBLIC=before\n")
    def fail(*args):
        raise OSError("fixture")
    monkeypatch.setattr(fs.os, "replace", fail)
    with pytest.raises(OSError):
        write_env({"PRIVATE_TOKEN": token_hex()}, actor=EDITOR, summary="Credential updated")
    assert env.read_text() == "PUBLIC=before\n"
    assert not list(env.parent.glob("*.tmp"))


def test_wizard_environment_initialization_records_once_with_request_actor(env, monkeypatch):
    template = env.parent / "defaults"
    template.write_text("# fixture\nFEATURE=one\n")
    monkeypatch.setattr(settings, "ENV_EXAMPLE_PATH", str(template))
    with actor_scope(EDITOR):
        assert settings.ensure_env_file()
        assert not settings.ensure_env_file()
    row, = RevisionStore().list()
    assert row.actor_id == EDITOR.id and row.target == "env" and row.state == "committed"
    assert env.read_bytes() == template.read_bytes()


def test_env_writer_replays_literal_quotes_and_multiline_values_exactly(env):
    from services.env_writes import write_env

    initial = '"previously quoted"'
    updated = "first\nsecond"
    for value in (initial, updated, initial):
        write_env({"PUBLIC": value}, actor=EDITOR, summary="Restore a setting")
        assert dotenv_values(env, interpolate=False)["PUBLIC"] == value


@pytest.mark.parametrize("binding", ["FLAG\n", "FLAG=\n", ""])
def test_env_undo_distinguishes_standalone_empty_and_absent_bindings(env, binding):
    from services import config_writers

    env.write_text("# keep\n" + binding)
    revision = config_writers.write_env({"FLAG": "updated"}, actor=EDITOR, summary="Update flag")
    config_writers.write_env({"OTHER": "keep"}, actor=EDITOR, summary="Independent edit")
    result = config_writers.undo(revision, actor=EDITOR)
    assert result.ok
    assert env.read_text() == "# keep\n" + binding + "OTHER=keep\n"
    reconstructed = dotenv_values(env, interpolate=False)
    if binding:
        assert reconstructed["FLAG"] == (None if binding == "FLAG\n" else "")
    else:
        assert "FLAG" not in reconstructed
    assert config_writers.undo(result.new_rev, actor=EDITOR).ok
    assert dotenv_values(env, interpolate=False) == {"FLAG": "updated", "OTHER": "keep"}


def test_env_undo_refuses_unsupported_binding_atomically(env):
    from services import config_writers
    from services.env_writes import write_env_text

    env.write_text("first.key=before\nPUBLIC=before\n")
    updated = "first.key=after\nPUBLIC=after\n"
    revision = write_env_text(updated, actor=EDITOR, summary="Import fixture", path=env)
    result = config_writers.undo(revision, actor=EDITOR)
    assert not result.ok and "environment binding" in result.reason.lower()
    assert env.read_text() == updated
    assert [row.rev for row in RevisionStore().list()] == [revision]


def test_changed_file_hash_blocks_environment_restore_before_writing(env):
    from services.config_state import file_hash
    from services.env_writes import restore_env_fields

    env.write_text("FLAG=after\n")
    digest = file_hash(env.read_bytes())
    env.write_text("# changed on disk\nFLAG=after\n")
    with pytest.raises(ValueError, match="changed"):
        restore_env_fields({"FLAG": "after"}, [{"path": "FLAG", "before": "after", "after": "before"}],
                           actor=EDITOR, summary="Undo", undo_of=1, expected_hash=digest)
    assert env.read_text() == "# changed on disk\nFLAG=after\n"


def test_selective_rebuild_rollback_preserves_a_standalone_setting(env):
    from services.config_state import file_hash
    from services.env_writes import rollback_env_file, write_env

    original = "FLAG\n"
    env.write_text(original)
    write_env({"FLAG": "enabled"}, actor=EDITOR, summary="Set flag")
    written = file_hash(env.read_bytes())
    write_env({"OTHER": "keep"}, actor=EDITOR, summary="Independent edit")
    rollback_env_file(env, original, written, {"FLAG": "enabled"}, actor=EDITOR, summary="Rollback")
    assert env.read_text() == "FLAG\nOTHER=keep\n"


@pytest.mark.asyncio
async def test_yaml_read_and_wizard_write_run_off_event_loop_with_operator(env, monkeypatch):
    import asyncio
    import threading
    from api import config, wizard
    from services.config_actor import current_actor
    import settings
    event_loop_tid = threading.get_ident()
    observed = []
    def fail_write(*args, **kwargs):
        observed.append((threading.get_ident(), current_actor()))
        raise ValueError("synthetic stop before websocket")
    def read_yaml():
        observed.append((threading.get_ident(), current_actor()))
        return {"voice":"public"}
    monkeypatch.setattr(settings, "CONFIG_PATH", str(env))
    env.write_text("PUBLIC=yes\n")
    monkeypatch.setattr(config, "_read_merged_config_dict", read_yaml)
    monkeypatch.setattr(wizard, "upsert_env_vars", fail_write)
    with actor_scope(EDITOR):
        assert (await config.get_yaml_config())["content"]
        assert not (await wizard.switch_local_model(wizard.ModelSwitchRequest(stt_backend="vosk")))["success"]
    assert len(observed) == 2
    assert all(tid != event_loop_tid and actor == EDITOR for tid, actor in observed)


def test_rebuild_dispatch_carries_actor_as_explicit_worker_argument(monkeypatch):
    from api import rebuild_jobs
    from services.config_actor import current_actor
    from contextvars import Context
    captured = []
    def worker(job_id, backend):
        captured.append(current_actor())
    class Detached:
        def __init__(self, *, target, args, daemon):
            self.target, self.args = target, args
        def start(self):
            assert EDITOR in self.args
            Context().run(self.target, *self.args)
    monkeypatch.setattr(rebuild_jobs, "get_enabled_backends", lambda: {})
    monkeypatch.setattr(rebuild_jobs, "_rebuild_worker", worker)
    monkeypatch.setattr(rebuild_jobs, "_active_rebuild", False)
    monkeypatch.setattr(rebuild_jobs.threading, "Thread", Detached)
    with actor_scope(EDITOR):
        result = rebuild_jobs.start_rebuild_job(next(iter(rebuild_jobs.BACKEND_BUILD_ARGS)))
    assert "job_id" in result and captured == [EDITOR]


@pytest.mark.asyncio
async def test_system_directory_and_vertex_credential_writes_keep_worker_actor(env, monkeypatch):
    import io
    import json
    import threading
    from starlette.datastructures import UploadFile
    from api import config, system
    from services.config_actor import current_actor
    event_loop_tid = threading.get_ident()
    workers = []
    def probe(*args):
        workers.append((threading.get_ident(), current_actor()))
        return {}
    monkeypatch.setattr(system, "_fix_directory_issues", probe)
    monkeypatch.setattr(config, "VERTEX_CREDENTIALS_PATH", str(env.parent / "test-credential.json"))
    monkeypatch.setattr(config, "_upsert_env_key", probe)
    upload = UploadFile(filename="test.json", file=io.BytesIO(json.dumps({
        "type":"service_account", "project_id":"fixture", "private_key":"invented", "client_email":"example"
    }).encode()))
    with actor_scope(EDITOR):
        await system.fix_directory_issues()
        assert (await config.upload_vertex_credentials(upload))["status"] == "success"
    assert len(workers) == 2
    assert all(tid != event_loop_tid and actor == EDITOR for tid, actor in workers)
