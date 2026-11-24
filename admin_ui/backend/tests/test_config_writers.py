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
