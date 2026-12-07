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


def test_interrupted_post_write_commit_recovers_without_duplicate_external(paths, monkeypatch):
    from services.config_actor import SYSTEM
    from services.config_writers import write_yaml
    path = Path(settings.LOCAL_CONFIG_PATH)
    path.write_text("voice: old\n")
    def crash(*args, **kwargs):
        raise OSError("fixture journal unavailable")
    with monkeypatch.context() as mp:
        mp.setattr(RevisionStore,"finish_many",crash)
        write_yaml("voice: new\n", actor=SYSTEM, summary="Voice")
    assert path.read_text() == "voice: new\n"
    assert RevisionStore().list()[0].state == "pending"
    assert detect_external("yaml") is None
    row, = RevisionStore().list()
    assert row.state == "committed" and row.actor_type == "system"


def test_external_file_edit_after_undo_read_aborts_without_overwriting(paths, monkeypatch):
    from services.config_actor import SYSTEM
    from services import config_writers, config_undo
    path = Path(settings.LOCAL_CONFIG_PATH)
    path.write_text("voice: old\n")
    rev = config_writers.write_yaml("voice: new\n", actor=SYSTEM, summary="Voice")
    def concurrent_edit(*args):
        path.write_text("voice: new\nkeep: touch\n")
    monkeypatch.setattr(config_undo,"_validate_yaml",concurrent_edit)
    assert not config_writers.undo(rev, actor=SYSTEM).ok
    assert path.read_text() == "voice: new\nkeep: touch\n"


def test_malformed_local_override_keeps_startup_repair_available(paths):
    from fastapi import HTTPException
    from services.config_writers import refresh_history
    Path(settings.CONFIG_PATH).write_text("voice: old\n")
    Path(settings.LOCAL_CONFIG_PATH).write_text("bad: [\n")
    Path(settings.ENV_PATH).write_text("ORDINARY_ALIAS=fixture-is-private\n")
    assert refresh_history(startup=True) == ["env"]
    assert RevisionStore().baseline("env") is None
    with pytest.raises(HTTPException) as exc:
        refresh_history()
    assert exc.value.status_code == 503
    Path(settings.LOCAL_CONFIG_PATH).write_text("{}\n")
    assert refresh_history() == []


def test_base_yaml_external_edit_is_visible_once_in_history_and_call_comparison(paths):
    from datetime import datetime, timedelta, timezone
    from services.config_writers import refresh_history
    base = Path(settings.CONFIG_PATH)
    base.write_text("providers:\n  demo:\n    model: first\n")
    assert refresh_history(startup=True) == []
    start = datetime.now(timezone.utc) - timedelta(seconds=1)
    base.write_text("providers:\n  demo:\n    model: second\n")
    assert refresh_history() == []
    assert refresh_history() == []
    history = RevisionStore()
    row, = history.list()
    assert (row.target, row.actor_type) == ("yaml:base", "external")
    assert row.changes == [{"path":"providers.demo.model", "before":"first", "after":"second"}]
    last = datetime.now(timezone.utc) + timedelta(seconds=1)
    assert [r.rev for r in history.committed_between(start, last, "any-agent")] == [row.rev]


@pytest.mark.asyncio
async def test_call_compare_returns_observed_base_revision_without_credential_values(paths, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from api import calls
    from src.core.call_history import CallRecord
    base = Path(settings.CONFIG_PATH)
    base.write_text("providers:\n  demo:\n    api_key: fixture-original\n")
    assert detect_external("yaml:base") is None
    before = datetime.now(timezone.utc) - timedelta(seconds=1)
    base.write_text("providers:\n  demo:\n    api_key: fixture-replacement\n")
    revision = detect_external("yaml:base")
    after = datetime.now(timezone.utc) + timedelta(seconds=1)
    row = CallRecord(call_id="later", context_name="sales", start_time=after)
    other = CallRecord(call_id="earlier", context_name="sales", start_time=before)
    store = SimpleNamespace(get_by_call_id=AsyncMock(return_value=row),
                            previous_successful_call=AsyncMock(return_value=(other, "legacy record")))
    monkeypatch.setattr(calls, "_get_call_history_store", lambda: store)
    response = await calls.compare_call("later", "last_good")
    assert [r["rev"] for r in response["revisions_between"]] == [revision]
    assert response["differences"] == [{"field":"providers.demo.api_key", "this":"changed", "other":"changed"}]
    assert "fixture-" not in str(response)
