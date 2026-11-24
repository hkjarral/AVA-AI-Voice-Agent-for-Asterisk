from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import pytest
import settings
from agents_store import AgentsStore
from services import config_writers as writers
from services.config_actor import SYSTEM
from services.config_state import file_hash
from services.revisions import RevisionStore


@pytest.fixture
def files(tmp_path, monkeypatch):
    for key, name in (("ENV_PATH", ".env"), ("CONFIG_PATH","base.yaml"), ("LOCAL_CONFIG_PATH","local.yaml")):
        path = tmp_path / name
        path.write_text("")
        monkeypatch.setattr(settings, key, str(path))
    monkeypatch.setenv("AGENTS_DB_PATH",str(tmp_path / "agents.db"))
    return tmp_path


def outage():
    return patch.object(RevisionStore, "__init__", side_effect=OSError("private-fixture-error"))


def test_recovered_gap_survives_restart_and_records_durable_receipt_once(files):
    local = Path(settings.LOCAL_CONFIG_PATH)
    local.write_text("voice: previous\n")
    writers.refresh_history()
    with outage():
        writers.write_yaml("voice: updated\n",actor=SYSTEM,summary="Edit")
    markers = [p for p in writers._gap_markers(writers._history_path()) if p.exists()]
    assert markers and markers[0].stat().st_size
    assert b"private-fixture-error" not in markers[0].read_bytes()
    since = writers.history_gaps.read(markers[0])[0][1]
    writers._gap_paths.clear()
    assert writers.history_incomplete()
    with ThreadPoolExecutor(max_workers=3) as pool:
        assert list(pool.map(lambda _: writers.refresh_history(),range(3))) == [[], [], []]
    store = RevisionStore()
    external, = store.list(target="yaml")
    assert external.actor_type == "external" and external.changes[0]["before"] == "previous"
    gap, = store.list(target="history")
    assert gap.changes == gap.inverse == [] and gap.summary == f"History was incomplete from {since} to {gap.ts}."
    assert "voice" not in gap.summary and not writers.history_incomplete()
    with outage():
        writers.write_yaml("voice: later\n",actor=SYSTEM,summary="Edit")
    writers.refresh_history()
    assert len(store.list(target="history")) == 2


def test_gap_before_first_baseline_records_only_confirmed_writes(files):
    local = Path(settings.LOCAL_CONFIG_PATH)
    local.write_text("label: original\n")
    Path(settings.ENV_PATH).write_text("PUBLIC=untouched\n")
    with AgentsStore() as agents:
        with outage():
            writers.write_yaml("label: updated\n",actor=SYSTEM,summary="Edit")
            agents.create(display_name="New",provider="local",prompt="Private fixture prompt")
    writers._gap_paths.clear()
    writers.refresh_history()
    store = RevisionStore()
    for target in ("yaml", "agent:new"):
        row, = store.list(target=target)
        assert row.actor_type == "external" and row.changes == row.inverse == []
    assert store.list(target="env") == []
    assert len(store.list(target="history")) == 1 and not writers.history_incomplete()


def test_failed_probe_keeps_gap_until_full_scan(files, monkeypatch):
    with outage():
        writers.write_yaml("label: updated\n",actor=SYSTEM,summary="Edit")
    with monkeypatch.context() as m:
        m.setattr("services.agent_writes.observe_agents",lambda *_: (_ for _ in ()).throw(OSError("private")))
        assert "agents" in writers.refresh_history(startup=True)
    assert writers.history_incomplete() and not RevisionStore().list(target="history")
    writers.refresh_history()
    assert not writers.history_incomplete() and len(RevisionStore().list(target="history")) == 1


def test_base_comment_only_edit_advances_hash_without_revision(files):
    base = Path(settings.CONFIG_PATH)
    base.write_text("voice: unchanged\n")
    assert writers.detect_external("yaml:base") is None
    base.write_text("# operator comment\nvoice: unchanged\n")
    assert writers.detect_external("yaml:base") is None
    store = RevisionStore()
    assert store.baseline("yaml:base")[0] == store.document_digest(file_hash(base.read_bytes()))
    assert store.list(target="yaml:base") == []
    base.write_text("voice: new\n")
    assert writers.detect_external("yaml:base") and len(store.list(target="yaml:base")) == 1


def test_committed_receipt_is_idempotent_after_cleanup_interruption(files, monkeypatch):
    # An older release used a zero-length marker. Its mtime supplies the only known bound.
    marker, _ = writers._gap_markers(writers._history_path())
    marker.touch()
    with monkeypatch.context() as m:
        def interrupted(_marker):
            raise OSError("Interrupted after receipt commit")
        m.setattr(writers.history_gaps, "remove_gap_marker", interrupted)
        assert writers.refresh_history(startup=True)
    assert writers.history_incomplete()
    receipt, = RevisionStore().list(target="history")
    writers._gap_paths.clear()
    assert writers.refresh_history() == [] and not writers.history_incomplete()
    assert [r.rev for r in RevisionStore().list(target="history")] == [receipt.rev]
    assert not RevisionStore().list(target="yaml")


def test_failed_resource_write_is_not_reported_as_an_external_edit(files, monkeypatch):
    def failed(*args):
        raise OSError("private write failure")
    monkeypatch.setattr(writers, "_persist_yaml", failed)
    with outage(), pytest.raises(OSError):
        writers.write_yaml("label: unsaved\n", actor=SYSTEM, summary="Failed edit")
    writers.refresh_history()
    store = RevisionStore()
    assert not store.list(target="yaml") and len(store.list(target="history")) == 1


def test_fallback_volume_gap_survives_restart_and_new_history_database(files, monkeypatch):
    operator = files / "operator-directory"
    operator.write_text("temporarily unavailable")
    monkeypatch.setenv("AGENTS_DB_PATH",str(operator / "agents.db"))
    writers.write_yaml("label: repair\n", actor=SYSTEM, summary="Repair")
    _, fallback = writers._gap_markers(writers._history_path())
    assert fallback.is_file() and b"label" not in fallback.read_bytes()
    writers._gap_paths.clear()
    operator.unlink()
    operator.mkdir()
    writers.refresh_history()
    assert not fallback.exists() and not writers.history_incomplete()
    assert RevisionStore().list(target="yaml")[0].actor_type == "external"
    assert len(RevisionStore().list(target="history")) == 1


def test_two_admin_processes_reconcile_one_durable_gap(files):
    import subprocess
    import sys

    with outage():
        writers.write_yaml("label: saved\n", actor=SYSTEM, summary="Recovery")
    script = """
from pathlib import Path
import settings, sys
from services.config_writers import refresh_history
root = Path(sys.argv[1])
settings.LOCAL_CONFIG_PATH = str(root / 'local.yaml')
settings.ENV_PATH = str(root / '.env')
settings.CONFIG_PATH = str(root / 'base.yaml')
assert refresh_history() == []
"""
    children = [subprocess.Popen([sys.executable,"-c",script,str(files)]) for _ in range(2)]
    try:
        for child in children:
            assert child.wait(timeout=15) == 0
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
                child.wait()
    store = RevisionStore()
    assert len(store.list(target="history")) == len(store.list(target="yaml")) == 1
    assert not writers.history_incomplete()
