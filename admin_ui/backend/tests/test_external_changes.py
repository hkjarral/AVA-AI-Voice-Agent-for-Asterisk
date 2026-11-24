from pathlib import Path

import pytest

import settings
from services.revisions import RevisionStore
from services.config_writers import detect_external


@pytest.fixture
def paths(tmp_path, monkeypatch):
    for attr, filename in (("CONFIG_PATH","base.yaml"), ("LOCAL_CONFIG_PATH","local.yaml"), ("ENV_PATH",".env")):
        path = tmp_path / filename
        path.write_text("")
        monkeypatch.setattr(settings, attr, str(path))
    monkeypatch.setenv("AGENTS_DB_PATH", str(tmp_path / "agents.db"))
    return tmp_path


def test_external_yaml_edit_has_one_committed_journal_entry(paths):
    path = Path(settings.LOCAL_CONFIG_PATH)
    path.write_text("voice: alpha\n")
    assert detect_external("yaml") is None
    path.write_text("voice: beta\n")
    rev = detect_external("yaml")
    assert detect_external("yaml") is None
    row = RevisionStore().get(rev)
    assert row.actor_type == "external" and row.state == "committed"
    assert row.changes == [{"path":"voice","before":"alpha","after":"beta"}]


def test_external_secret_rotation_is_detected_without_persisting_values(paths):
    path = Path(settings.ENV_PATH)
    path.write_text("TEST_API_KEY=fixture-value-before\n")
    detect_external("env")
    path.write_text("TEST_API_KEY=fixture-value-after\n")
    row = RevisionStore().get(detect_external("env"))
    assert row.has_secret_change and row.changes == [
        {"path":"TEST_API_KEY","before":{"secret":True},"after":{"secret":True}}]
    assert (paths / "revision-state.key").stat().st_mode & 0o777 == 0o600
    for file in paths.glob("config_revisions.db*"):
        assert b"fixture-value-" not in file.read_bytes()
    assert detect_external("env") is None
