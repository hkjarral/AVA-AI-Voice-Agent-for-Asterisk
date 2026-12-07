# SPDX-License-Identifier: Elastic-2.0
"""Crash boundaries of the volume worker, independently of Docker orchestration."""
import json
import os
from pathlib import Path
import sqlite3

import pytest

from ava_bot import migration


def test_removal_capability_probe_has_no_volume_transaction_or_state_side_effect(tmp_path,monkeypatch):
    monkeypatch.setattr(migration,'VolumeTransaction',lambda *a,**k:(_ for _ in ()).throw(AssertionError('state constructor ran')))
    assert migration.removal_capabilities()=={'protocol':'optional-removal','version':1,
        'features':['receipt_invalidation','notification_ack','verified_erase','authorized_inbound_return','retained_reinstall']}
    assert list(tmp_path.iterdir())==[]


def operation(**changes):
    return dict(id='current-operation', kind='migrate', direction='forward', epoch=2,
                source='legacy:synthetic', destination='/var/lib/ava-bot/harness',
                install_id='synthetic-install', manifest_sha256=None, state='started',
                authoritative='legacy:synthetic', completed_at=None) | changes


@pytest.fixture
def worker(tmp_path):
    root = tmp_path / 'bot'
    root.mkdir()
    return migration.VolumeTransaction(root, owner=(os.getuid(), os.getgid()))


@pytest.fixture
def source(tmp_path):
    root = tmp_path / 'legacy'
    root.mkdir(mode=0o700)
    (root / 'keys').mkdir(mode=0o700)
    (root / 'keys' / 'private').write_bytes(b'synthetic-key')
    (root / 'keys' / 'private').chmod(0o600)
    with sqlite3.connect(root / 'agent.db') as db:
        db.execute('CREATE TABLE events(value TEXT)')
        db.execute("INSERT INTO events VALUES('before-copy')")
    return root


def staged(worker, source):
    digest = worker.stage(source)
    op = operation(manifest_sha256=digest)
    worker.seal(op, {'agent': {'installed': True}})
    return op


def test_checkpoint_copy_preserves_modes_and_verifies_content(worker, source):
    op = staged(worker, source)
    assert worker.verify(worker.staging, op)
    assert (worker.staging / 'keys' / 'private').stat().st_mode & 0o777 == 0o600
    with sqlite3.connect(worker.staging / 'agent.db') as db:
        assert db.execute('SELECT value FROM events').fetchone()[0] == 'before-copy'
    (worker.staging / 'keys' / 'private').write_bytes(b'changed')
    assert not worker.verify(worker.staging, op)


@pytest.mark.parametrize('kind', ['symlink', 'fifo'])
def test_special_files_are_refused_before_publication(worker, source, tmp_path, kind):
    if kind == 'symlink':
        (source / 'outside').symlink_to(tmp_path)
    else:
        os.mkfifo(source / 'pipe')
    with pytest.raises(migration.UnsafeState):
        worker.stage(source)
    assert not worker.live.exists()


def test_parent_symlink_is_refused(worker, source, tmp_path):
    (tmp_path / 'alias').symlink_to(source)
    with pytest.raises(migration.UnsafeState):
        worker.stage(tmp_path / 'alias')


def test_seal_flushes_metadata_before_directories(worker, source):
    events = []
    worker.boundary = events.append
    staged(worker, source)
    assert events.index('manifest_fsynced') < events.index('directories_fsynced')
    assert events.index('intent_fsynced') < events.index('directories_fsynced')
    assert events.index('marker_fsynced') < events.index('directories_fsynced')


def test_publish_journals_before_displace_and_keeps_last_good(worker, source):
    worker.live.mkdir()
    (worker.live / 'last-good').write_text('keep')
    op = staged(worker, source)
    events = []
    worker.boundary = events.append
    def publishing(path):
        assert worker.live.exists() and worker.staging.exists()
        events.append('journal_publishing')
    worker.publish(op, publishing=publishing)
    assert events.index('journal_publishing') < events.index('displaced')
    assert events.index('displace_parent_fsynced') < events.index('published')
    assert events.index('published') < events.index('publish_parent_fsynced')
    assert (worker.displaced(op) / 'last-good').read_text() == 'keep'
    assert worker.read_marker(worker.live, op) == migration.marker(op)


def test_receipt_requires_completed_matching_live_and_is_invalidated(worker, source):
    op = staged(worker, source)
    worker.publish(op, publishing=lambda path: None)
    with pytest.raises(migration.UnsafeState):
        worker.issue_receipt(op)
    completed = op | {'state': 'completed', 'authoritative': 'harness', 'completed_at': 123.0}
    worker.issue_receipt(completed)
    receipt = json.loads(worker.receipt.read_text())
    assert receipt['operation_id'] == op['id'] and receipt['journal_completed_at'] == 123.0
    assert receipt['receipt_version'] == 1 and worker.receipt.stat().st_mode & 0o777 == 0o644
    worker.invalidate_receipt()
    assert not worker.receipt.exists()
    with pytest.raises(migration.UnsafeState):
        worker.issue_receipt(completed | {'id': 'older-operation'})


def test_back_state_never_issues_receipt(worker, source):
    op = staged(worker, source)
    worker.publish(op, publishing=lambda path: None)
    with pytest.raises(migration.UnsafeState):
        worker.issue_receipt(op | {'direction': 'back', 'state': 'completed', 'authoritative': 'legacy:fresh'})


def test_recovery_after_displacement_restores_last_good_without_reidentifying(worker, source):
    worker.live.mkdir()
    (worker.live / 'last-good').write_text('keep')
    op = staged(worker, source)
    def crash(event):
        if event == 'displace_parent_fsynced':
            raise InterruptedError('synthetic interruption')
    worker.boundary = crash
    with pytest.raises(InterruptedError):
        worker.publish(op, publishing=lambda path: None)
    worker.boundary = lambda event: None
    assert worker.recover(op) == 'restored'
    assert (worker.live / 'last-good').read_text() == 'keep'
    assert op['id'] == 'current-operation' and not worker.receipt.exists()


def test_older_live_marker_never_completes_current_operation(worker, source):
    old = staged(worker, source)
    worker.publish(old, publishing=lambda path: None)
    assert worker.recover(old | {'id': 'different', 'epoch': 3}) == 'aborted'
    assert worker.read_marker(worker.live, old)['operation_id'] == old['id']


def test_crash_after_publication_can_complete_and_reissue_receipt(worker, source):
    op = staged(worker, source)
    worker.publish(op, publishing=lambda path: None)
    assert worker.recover(op) == 'complete'
    worker.issue_receipt(op | {'state': 'completed', 'authoritative': 'harness', 'completed_at': 123.0})
    assert worker.receipt.is_file()


def test_initialization_creates_empty_schema_and_complete_metadata(worker):
    worker.stage()
    op = operation(kind='initialize', source='none', manifest_sha256=None)
    worker.seal(op, {'agent': {'installed': True}})
    worker.publish(op, publishing=lambda path: None)
    with sqlite3.connect(worker.live / 'agent.db') as db:
        assert db.execute('SELECT count(*) FROM turn_state').fetchone()[0] == 0
    assert worker.read_marker(worker.live, op)['kind'] == 'initialize'


@pytest.mark.parametrize('boundary', ['checkpointed', 'copied_file_fsynced', 'manifest_fsynced',
    'intent_fsynced', 'marker_fsynced', 'directories_fsynced', 'verified', 'displaced',
    'displace_parent_fsynced', 'published', 'publish_parent_fsynced'])
def test_every_interruption_keeps_a_recoverable_authoritative_copy(worker, source, boundary):
    worker.live.mkdir()
    (worker.live / 'last-good').write_bytes(b'old-state')
    op = operation()
    def crash(event):
        if event == boundary:
            raise InterruptedError(event)
    worker.boundary = crash
    with pytest.raises(InterruptedError):
        digest = worker.stage(source)
        op = operation(manifest_sha256=digest)
        worker.seal(op, {'agent': {'installed': True}})
        worker.publish(op, publishing=lambda path: None)
    worker.boundary = lambda event: None
    outcome = worker.recover(op)
    if outcome == 'complete':
        with sqlite3.connect(worker.live / 'agent.db') as db:
            assert db.execute('SELECT value FROM events').fetchone()[0] == 'before-copy'
        assert (worker.displaced(op) / 'last-good').read_bytes() == b'old-state'
    else:
        assert (worker.live / 'last-good').read_bytes() == b'old-state'
    assert not worker.receipt.exists()


def test_simulated_unflushed_metadata_loss_never_publishes_incomplete_copy(worker, source):
    worker.live.mkdir()
    (worker.live / 'last-good').write_text('old')
    op = staged(worker, source)
    # Model a host loss of an entry before the final staging-directory barrier.
    (worker.staging / 'keys' / 'private').unlink()
    assert worker.recover(op) == 'aborted'
    assert (worker.live / 'last-good').read_text() == 'old'


def test_completed_copy_does_not_reject_package_own_later_writes(worker, source):
    op = staged(worker, source)
    worker.publish(op, publishing=lambda path: None)
    with sqlite3.connect(worker.live / 'agent.db') as db:
        db.execute("INSERT INTO events VALUES('package-write')")
    completed = op | {'state': 'completed', 'authoritative': 'harness', 'completed_at': 123.0}
    worker.issue_receipt(completed)
    assert worker.recover(completed) == 'complete'


def test_back_publishes_to_fresh_volume_root_and_keeps_existing_legacy(worker, source, tmp_path):
    fresh = tmp_path / 'fresh-rollback'
    fresh.mkdir()
    back = migration.VolumeTransaction(fresh, owner=(os.getuid(), os.getgid()), live_name='state')
    digest = back.stage(source)
    op = operation(direction='back', source='/var/lib/ava-bot/harness',
                   destination='legacy:synthetic_agent_private_r2', authoritative='harness', manifest_sha256=digest)
    back.seal(op, {'agent': {'installed': True}})
    back.publish_back(op, publishing=lambda path: None)
    assert (fresh / 'agent.db').is_file() and not (fresh / 'state').exists()
    assert back.verify(fresh, op)
    assert (source / 'keys' / 'private').read_bytes() == b'synthetic-key'
    assert not back.receipt.exists()


def test_back_refuses_existing_nonempty_volume(worker, source, tmp_path):
    digest = worker.stage(source)
    op = operation(direction='back', destination='legacy:fresh', manifest_sha256=digest)
    worker.seal(op, {'agent': {'installed': True}})
    (worker.root / 'existing-data').write_text('untouched')
    with pytest.raises(migration.UnsafeState):
        worker.publish_back(op, publishing=lambda path: None)
    assert (worker.root / 'existing-data').read_text() == 'untouched'


def committed(worker, source):
    op = staged(worker, source)
    worker.publish(op, publishing=lambda path: None)
    return op | {'state': 'completed', 'authoritative': 'harness', 'completed_at': 123.0}


def test_reconcile_reissues_after_completed_before_receipt_crash_and_reuses_valid(worker, source):
    done = committed(worker, source)
    assert worker.reconcile_receipt(done, done) == 'issued'
    before = worker.receipt.read_bytes()
    assert worker.reconcile_receipt(done, done) == 'reused'
    assert worker.receipt.read_bytes() == before


def test_reconcile_restored_last_good_requires_latest_completed_marker_match(worker, source):
    done = committed(worker, source)
    failed = done | {'id': 'failed-new-operation', 'epoch': 3, 'state': 'failed'}
    assert worker.reconcile_receipt(failed, done) == 'issued'
    worker.invalidate_receipt()
    with pytest.raises(migration.UnsafeState):
        worker.reconcile_receipt(failed, done | {'id': 'unsupported-completed-row'})
    assert not worker.receipt.exists()


def test_reconcile_open_operation_never_reissues_older_live_receipt(worker, source):
    done = committed(worker, source)
    worker.issue_receipt(done)
    open_operation = done | {'id': 'open-new-operation', 'epoch': 3, 'state': 'publishing'}
    with pytest.raises(migration.UnsafeState):
        worker.reconcile_receipt(open_operation, done)
    assert not worker.receipt.exists()


def test_reconcile_completed_back_and_absent_journal_leave_no_receipt(worker, source):
    done = committed(worker, source)
    worker.issue_receipt(done)
    back = done | {'id': 'back-operation', 'epoch': 3, 'direction': 'back', 'authoritative': 'legacy:fresh'}
    assert worker.reconcile_receipt(back, back) == 'disabled'
    assert not worker.receipt.exists()
    assert worker.reconcile_receipt(None, None) == 'disabled'


def test_reconcile_replaces_nonfinite_receipt_timestamp(worker, source):
    done = committed(worker, source)
    worker.issue_receipt(done)
    value = json.loads(worker.receipt.read_text())
    value['written_at'] = float('inf')
    worker.receipt.write_text(json.dumps(value))
    assert worker.reconcile_receipt(done, done) == 'issued'
    assert json.loads(worker.receipt.read_text())['written_at'] < float('inf')


def test_content_manifest_digest_uses_paths_and_contents_not_metadata(worker,source):
    first=worker.stage(source)
    (source/'keys'/'private').chmod(0o640)
    os.utime(source/'keys'/'private',(10,10))
    second=worker.stage(source)
    assert second==first
    assert (worker.staging/'keys'/'private').stat().st_mode&0o777==0o640


def test_same_filesystem_nested_bind_mount_is_rejected(worker,source,monkeypatch):
    monkeypatch.setattr(migration,'mount_points',lambda:[source,source/'keys'])
    with pytest.raises(migration.UnsafeState):worker.stage(source)


def test_recovery_reflushes_staging_entries_before_resuming_publication(worker,source):
    op=staged(worker,source)
    events=[];worker.boundary=events.append
    assert worker.recover(op)=='resume'
    assert events.index('recovery_files_fsynced')<events.index('recovery_directories_fsynced')


def test_recovery_flushes_live_parent_before_allowing_journal_completion(worker,source):
    op=staged(worker,source);worker.publish(op,publishing=lambda path:None)
    events=[];worker.boundary=events.append
    assert worker.recover(op)=='complete'
    assert 'recovered_publish_parent_fsynced' in events


@pytest.mark.parametrize('failed_walk',[1,2])
def test_recovery_cannot_resume_when_a_flush_traversal_fails(worker,source,monkeypatch,failed_walk):
    op=staged(worker,source)
    original_walk=os.walk;original_scandir=os.scandir;walks=[0]
    def walk(path,*args,**kwargs):
        walks[0]+=1
        if walks[0]==failed_walk:
            def broken(directory):
                if Path(directory)==worker.staging/'keys':raise OSError('synthetic scandir I/O failure')
                return original_scandir(directory)
            with monkeypatch.context() as context:
                context.setattr(os,'scandir',broken)
                yield from original_walk(path,*args,**kwargs)
        else:yield from original_walk(path,*args,**kwargs)
    monkeypatch.setattr(os,'walk',walk)
    with pytest.raises(OSError,match='synthetic scandir'):
        worker.recover(op)
    assert not worker.live.exists() and not worker.receipt.exists()


def test_seal_cannot_claim_directory_barrier_when_traversal_fails(worker,source,monkeypatch):
    digest=worker.stage(source);op=operation(manifest_sha256=digest)
    original_scandir=os.scandir
    def broken(path):
        if not isinstance(path,int) and Path(path)==worker.staging/'keys':
            raise OSError('synthetic seal traversal failure')
        return original_scandir(path)
    monkeypatch.setattr(os,'scandir',broken)
    with pytest.raises(OSError,match='synthetic seal'):
        worker.seal(op,{'agent':{'installed':True}})
    assert not worker.live.exists()


def test_back_recovery_cannot_complete_when_flush_traversal_fails(worker,source,monkeypatch):
    digest=worker.stage(source)
    op=operation(direction='back',destination='legacy:fresh',manifest_sha256=digest)
    worker.seal(op,{'agent':{'installed':True}});worker.publish_back(op,publishing=lambda path:None)
    original_walk=os.walk;original_scandir=os.scandir
    def walk(path,*args,**kwargs):
        def broken(directory):
            if Path(directory)==worker.root/'keys':raise OSError('synthetic back traversal failure')
            return original_scandir(directory)
        with monkeypatch.context() as context:
            context.setattr(os,'scandir',broken)
            yield from original_walk(path,*args,**kwargs)
    monkeypatch.setattr(os,'walk',walk)
    with pytest.raises(OSError,match='synthetic back'):
        worker.recover_back(op)
