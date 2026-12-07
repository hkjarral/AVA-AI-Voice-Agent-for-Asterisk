from pathlib import Path
import sqlite3

import pytest

from services.config_state import observe
from services.revisions import Actor, RevisionStore


def test_no_database_or_empty_database_has_no_historical_reset(tmp_path):
    from services.journal_rekey import recover_journal_key
    path = tmp_path / 'private' / 'config_revisions.db'
    recover_journal_key(path)
    assert not path.parent.exists()
    store = RevisionStore(path)
    recover_journal_key(path)
    assert not store.list()


@pytest.mark.parametrize("interrupted", [False,True])
def test_lost_key_resets_unknowns_once_blocks_old_undo_and_resumes_tracking(tmp_path,monkeypatch,interrupted):
    from services import config_undo, journal_rekey
    path = tmp_path / 'private' / 'config_revisions.db'
    store = RevisionStore(path)
    actor = Actor('fixture','user')
    delta = [{'path':'prompt','before':'old','after':'current'}]
    old = store.begin(target='yaml',actor=actor,summary='Edit',changes=delta,inverse=delta,
                      base_hash='old',new_hash='current',has_secret_change=False)
    store.commit(old)
    observe(store,'yaml',{'prompt':'current'},'current')
    observe(store,'agent:old',{'slug':'old'},'old-agent')
    store.finish_agent_observation()
    pending = store.begin(target='env',actor=actor,summary='Interrupted change',changes=[],inverse=[],
                          base_hash='old-env',new_hash='new-env',has_secret_change=False)
    key = path.with_name('revision-state.key')
    previous = key.read_bytes()
    key.unlink()
    if interrupted:
        original = journal_rekey.installation_key
        def stop_after_publish(database):
            original(database)
            raise OSError("synthetic interruption")
        with monkeypatch.context() as patch:
            patch.setattr(journal_rekey,'installation_key',stop_after_publish)
            with pytest.raises(OSError,match='synthetic interruption'):
                journal_rekey.recover_journal_key(path)
        assert key.exists()
    journal_rekey.recover_journal_key(path)
    journal_rekey.recover_journal_key(path)
    refreshed = RevisionStore(path)
    assert key.read_bytes()!=previous
    reset, = [r for r in refreshed.list() if r.summary=='Digests re-keyed']
    assert reset.actor_type=='system' and reset.state=='committed' and reset.target=='history'
    assert refreshed.get(pending).state=='failed' and 'unknown' in refreshed.get(pending).fail_reason.lower()
    assert refreshed.baseline('yaml') is None and refreshed.agent_observed_at() is None
    assert observe(refreshed,'yaml',{'prompt':'current'},'current') is None
    assert not [r for r in refreshed.list() if r.actor_type=='external']
    new = observe(refreshed,'yaml',{'prompt':'later'},'later')
    assert refreshed.get(new).actor_type=='external'
    monkeypatch.setattr(config_undo,'RevisionStore',lambda:refreshed)
    assert 're-keyed' in config_undo.undo_revision(old, actor).reason
    assert journal_rekey.historical_undo_blocked(refreshed,[refreshed.get(old)])
    assert not journal_rekey.historical_undo_blocked(refreshed,[refreshed.get(new)])


def test_existing_store_can_never_continue_hashing_with_a_retired_key(tmp_path):
    from services.journal_rekey import recover_journal_key
    path=tmp_path/'config_revisions.db'
    stale=RevisionStore(path)
    observe(stale,'yaml',{'a':1},'original')
    key=path.with_name('revision-state.key')
    key.unlink()
    with pytest.raises(RuntimeError,match='reopen'):
        stale.document_digest('later')
    assert not key.exists()
    recover_journal_key(path)
    with pytest.raises(RuntimeError,match='reopen'):
        stale.document_digest('later')
    assert observe(RevisionStore(path),'yaml',{'a':1},'original') is None
