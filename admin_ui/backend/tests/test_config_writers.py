import pytest
from api import config
from services.config_actor import Actor, actor_scope
from services.revisions import RevisionStore
from services import config_writers


@pytest.fixture
def local(tmp_path, monkeypatch):
    path = tmp_path / "local.yaml"
    path.write_text("# keep this\nvoice: original\n")
    monkeypatch.setattr(config.settings, "LOCAL_CONFIG_PATH", str(path))
    monkeypatch.setattr(config.settings, "CONFIG_PATH", str(tmp_path / "base.yaml"))
    monkeypatch.setenv("AGENTS_DB_PATH", str(tmp_path / "agents.db"))
    return path


def test_normal_yaml_writer_preserves_comments_and_tracks_actor(local):
    with actor_scope(Actor("fixture", "user")):
        config._write_local_config("voice: next\n")
    assert local.read_text() == "# keep this\nvoice: next\n"
    row, = RevisionStore().list()
    assert row.actor_id == "fixture" and row.state == "committed"
    assert row.changes == [{"path":"voice","before":"original","after":"next"}]
    config._write_local_config("voice: next\n")
    assert len(RevisionStore().list()) == 1
    assert config_writers.detect_external("yaml") is None


def test_yaml_write_failure_records_failed_state(local, monkeypatch):
    def fail(*_args, **_kwargs):
        raise OSError("disk full")
    monkeypatch.setattr(config_writers, "_persist_yaml", fail)
    with pytest.raises(OSError):
        config._write_local_config("voice: next\n")
    assert local.read_text().endswith("voice: original\n")
    assert RevisionStore().list()[0].state == "failed"


def test_yaml_writer_observes_manual_edit_before_its_own(local):
    config_writers.detect_external("yaml")
    local.write_text("voice: manual\n")
    config._write_local_config("voice: next\n")
    rows = RevisionStore().list()
    assert [r.actor_type for r in rows] == ["system", "external"]
    assert rows[0].changes[0]["before"] == "manual"


@pytest.mark.parametrize("broken", ["open", "observe", "begin", "finish"])
def test_history_outage_still_persists_normal_yaml_once(local, monkeypatch, broken):
    from services.config_actor import SYSTEM

    def unavailable(*_args, **_kwargs):
        raise OSError("fixture journal unavailable")

    if broken == "observe":
        monkeypatch.setattr(config_writers, "observe", unavailable)
    else:
        monkeypatch.setattr(RevisionStore, {"open": "__init__", "begin": "begin", "finish": "finish_many"}[broken], unavailable)
    config_writers.write_yaml("voice: replacement\n", actor=SYSTEM, summary="Edit voice")
    assert "voice: replacement" in local.read_text()
    assert config_writers.history_incomplete()


def test_backup_import_is_one_operation_and_restores_yaml_if_environment_write_fails(local, monkeypatch):
    from services import env_writes
    from services.config_actor import SYSTEM

    env = local.with_name(".env")
    env.write_text("COLOR=first\n")
    monkeypatch.setattr(config.settings, "ENV_PATH", str(env))
    before = local.read_bytes()
    def fail(*args):
        raise OSError("private error detail")

    monkeypatch.setattr(env_writes, "_persist_env", fail)
    with pytest.raises(OSError, match="env"):
        config_writers.import_backup("voice: replaced\n", "COLOR=second\n", actor=SYSTEM)
    assert local.read_bytes() == before and env.read_text() == "COLOR=first\n"
    rows = RevisionStore().list()
    assert len(rows) == 2 and {r.state for r in rows} == {"failed"}
    assert rows[0].group_id == rows[1].group_id and rows[0].group_id


def test_repair_save_with_history_directory_unavailable_uses_resource_lock(local, monkeypatch):
    from services.config_actor import SYSTEM
    blocked = local.parent / "operator-storage-disabled"
    blocked.write_text("not a directory")
    monkeypatch.setenv("AGENTS_DB_PATH", str(blocked / "agents.db"))
    config_writers.write_yaml("voice: repaired\n", actor=SYSTEM, summary="Repair")
    assert "voice: repaired" in local.read_text()
    assert config_writers.history_incomplete()
    config_writers._gap_paths.clear()
    assert config_writers.history_incomplete()


def test_save_can_replace_older_yaml_native_values_and_keeps_the_history_readable(local):
    from services.config_actor import SYSTEM
    local.write_text("version: 2024-10-01\nclock: 2024-10-01T00:00:00Z\n"
                     "low: -.inf\nvalue: .nan\nblob: !!binary aGk=\nchoices: !!set {a: null, b: null}\n")
    config_writers.write_yaml("voice: repaired\n", actor=SYSTEM, summary="Repair")
    row, = RevisionStore().list()
    assert row.state == "committed" and len(row.changes) == 7
    assert not config_writers.history_incomplete()
