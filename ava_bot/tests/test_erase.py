# SPDX-License-Identifier: Elastic-2.0
"""Whole-store erasure is operation-bound, verified, durable and resumable."""
import os
import pytest


def test_offline_erase_records_sizes_verifies_empty_roots_and_reuses_receipt(tmp_path):
    from ava_bot.erase import erase
    roots=[tmp_path/'private',tmp_path/'public']
    for root in roots:root.mkdir(mode=0o700)
    harness=roots[0]/'harness';harness.mkdir()
    for name in ('agent.db','agent.db-wal','agent.db-shm'):(harness/name).write_bytes(b'fixture')
    (roots[1]/'bot.pub').write_bytes(b'public fixture')
    receipt=erase(roots,'a'*32)
    assert receipt['operation_id']=='a'*32
    assert sum(p['bytes'] for p in receipt['deleted'])==3*7+14
    assert list(roots[0].iterdir())==[roots[0]/'erase.json']
    assert list(roots[1].iterdir())==[]
    assert erase(roots,'a'*32)==receipt


def test_erase_refuses_other_operation_tombstone_and_never_follows_symlinks(tmp_path):
    from ava_bot.erase import erase
    from ava_bot.lifecycle import write
    root=tmp_path/'private';root.mkdir(mode=0o700)
    outside=tmp_path/'outside';outside.write_text('retained fixture')
    (root/'link').symlink_to(outside)
    write(root/'erase.json',{'operation_id':'b'*32,'deleted':[],'verified_at':1})
    with pytest.raises(ValueError):erase([root],'a'*32)
    assert outside.read_text()=='retained fixture'


def test_erase_never_follows_a_harness_directory_symlink(tmp_path):
    from ava_bot.erase import erase
    root=tmp_path/'private';root.mkdir(mode=0o700)
    outside=tmp_path/'outside';outside.mkdir()
    (outside/'agent.db').write_text('unrelated retained database')
    (root/'harness').symlink_to(outside,target_is_directory=True)
    erase([root],'a'*32)
    assert (outside/'agent.db').read_text()=='unrelated retained database'


@pytest.mark.parametrize('crash',['erase_manifest_fsynced','erase_ordered_entry','erase_absence_verified','erase_receipt_fsynced'])
def test_erase_recovery_keeps_original_byte_manifest_after_every_boundary(tmp_path,crash):
    from ava_bot.erase import erase
    class Death(BaseException):pass
    root=tmp_path/'private';root.mkdir(mode=0o700)
    (root/'harness').mkdir();(root/'harness/agent.db').write_bytes(b'fixture')
    def boundary(name):
        if name==crash:raise Death()
    with pytest.raises(Death):erase([root],'a'*32,boundary=boundary)
    receipt=erase([root],'a'*32)
    assert receipt['deleted']==[{'path':'0/harness/agent.db','bytes':7}]


def test_erase_refuses_insecure_root_without_chmod_or_deletion(tmp_path):
    from ava_bot.erase import erase
    root=tmp_path/'private';root.mkdir(mode=0o700)
    data=root/'agent.db';data.write_text('retained fixture')
    root.chmod(0o777)
    with pytest.raises(ValueError,match='permissions'):erase([root],'a'*32)
    assert data.read_text()=='retained fixture' and root.stat().st_mode&0o777==0o777
