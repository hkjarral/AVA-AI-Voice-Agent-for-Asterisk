import copy
import importlib.util
import json
import os
from pathlib import Path
import pytest

spec=importlib.util.spec_from_file_location('prep_record', Path(__file__).parents[2]/'cli/internal/prepare8/record.py')
record=importlib.util.module_from_spec(spec); spec.loader.exec_module(record)
NOW='2026-12-03T12:00:00Z'


def binding():
    return dict(install_path='/opt/ava',source_commit='a'*40,target_ref='v8.0.0',target_commit='b'*40,
        daemon_id='daemon',project='ava',selection_sha256='c'*64,prior_runtime_sha256='d'*64,
        configuration=dict(profile='prep_config_generation_v1',files_count=2,sha256='e'*64),
        tool_sha256='f'*64,readiness_evidence_sha256='0'*64)


def request(own=False):
    return dict(schema_version=1,generation=record.generation(binding()),own_backup_acknowledged=own,request_id='1'*32)


def make(own=False,existing=None):
    return record.make_record(request(own),binding(),{},dict(state='none'),now=NOW,existing=existing)


def test_generation_binds_order_independent_exact_profile():
    value=binding(); assert record.generation(dict(reversed(list(value.items()))))==record.generation(value)
    value['configuration']['sha256']='a'*64
    assert record.generation(value)!=record.generation(binding())


def test_own_ack_and_exact_replay():
    value=make(True)
    assert value['backup']==dict(state='own',acknowledged_at=NOW)
    assert make(True,existing=value)==value
    with pytest.raises(record.Conflict): make(False,existing=value)


def test_generation_conflict():
    req=request(); req['generation']='0'*64
    with pytest.raises(record.Conflict): record.make_record(req,binding(),{},dict(state='none'),now=NOW)


def test_expiry_and_clock_regression():
    value=make()
    assert value['expires_at']=='2026-12-03T12:15:00Z'
    for now in ['2026-12-03T12:15:00Z','2026-12-03T11:59:59Z']:
        with pytest.raises(record.Unavailable): record.validate_record(value,now=now)


@pytest.mark.parametrize('raw', [b'{}',b'{"schema_version":1,"schema_version":1}',b'x'*16385,b'{"x":NaN}'])
def test_bad_requests(raw):
    with pytest.raises(record.Unavailable): record.validate_request(raw)


def test_closed_private_record():
    value=make(); value['extra']='secret'
    with pytest.raises(record.Unavailable): record.validate_record(value,now=NOW)


def test_atomic_private_write_and_read(tmp_path):
    tmp_path.chmod(0o700); value=make()
    record.write_record(tmp_path,value,owner_uid=os.geteuid(),now=NOW)
    assert (tmp_path/'8.0.json').stat().st_mode & 0o777==0o600
    assert record.read_record(tmp_path,owner_uid=os.geteuid(),now=NOW)==value


def test_writer_refuses_symlink_and_unsafe_directory(tmp_path):
    tmp_path.chmod(0o700); outside=tmp_path/'outside'; outside.write_text('untouched')
    (tmp_path/'8.0.json').symlink_to(outside)
    with pytest.raises(record.Unavailable): record.write_record(tmp_path,make(),owner_uid=os.geteuid(),now=NOW)
    assert outside.read_text()=='untouched'
    (tmp_path/'8.0.json').unlink(); tmp_path.chmod(0o777)
    with pytest.raises(record.Unavailable): record.write_record(tmp_path,make(),owner_uid=os.geteuid(),now=NOW)


def verified():
    return dict(state='verified',receipt_id='a'*32,file_sha256='b'*64,
        file_identity=[1,2,os.geteuid(),os.getegid(),0o100600,256,1,1],completed_at='2026-12-03T11:59:59Z')


def test_verified_refuses_ack_and_false_replays():
    with pytest.raises(record.VerifiedBackupConflict, match='A verified backup is already recorded'):
        record.make_record(request(True),binding(),{},verified(),now=NOW)
    value=record.make_record(request(),binding(),{},verified(),now=NOW)
    assert record.make_record(request(),binding(),{},verified(),now=NOW,existing=value)==value


def test_expired_same_request_requires_new_id():
    value=make()
    with pytest.raises(record.Unavailable):
        record.make_record(request(),binding(),{},dict(state='none'),now='2026-12-03T12:15:00Z',existing=value)
    req=request(); req['request_id']='2'*32
    assert record.make_record(req,binding(),{},dict(state='none'),now='2026-12-03T12:15:00Z',existing=value)['request_id']=='2'*32


def test_writer_refuses_hardlink_and_malformed_existing(tmp_path):
    tmp_path.chmod(0o700); target=tmp_path/'8.0.json'; target.write_text('{}'); target.chmod(0o600)
    with pytest.raises(record.Unavailable): record.write_record(tmp_path,make(),owner_uid=os.geteuid(),now=NOW)
    target.write_text(json.dumps(make())); os.link(target,tmp_path/'second')
    with pytest.raises(record.Unavailable): record.write_record(tmp_path,make(),owner_uid=os.geteuid(),now=NOW)


def test_duplicate_private_json_refused():
    raw=json.dumps(make()).replace('"schema_version": 1','"schema_version":1,"schema_version":1').encode()
    with pytest.raises(record.Unavailable): record.validate_record(raw,now=NOW)


def test_fsync_failure_is_not_reported_success(tmp_path,monkeypatch):
    tmp_path.chmod(0o700)
    def broken(_): raise OSError('simulated')
    monkeypatch.setattr(record.os,'fsync',broken)
    with pytest.raises(record.Unavailable): record.write_record(tmp_path,make(),owner_uid=os.geteuid(),now=NOW)
    assert not (tmp_path/'8.0.json').exists()


def test_verified_replay_rechecks_receipt_identity():
    backup=verified()
    value=record.make_record(request(),binding(),{},backup,now=NOW)
    changed=copy.deepcopy(backup); changed['file_identity'][1]+=1
    with pytest.raises(record.Conflict):
        record.make_record(request(),binding(),{},changed,now=NOW,existing=value)


def test_verified_receipt_can_expire_before_preparation_record():
    backup=verified(); backup['completed_at']='2026-12-02T12:00:01Z'
    value=record.make_record(request(),binding(),{},backup,now=NOW)
    with pytest.raises(record.Unavailable):
        record.validate_record(value,now='2026-12-03T12:00:02Z')


def test_writer_refuses_clock_regressed_existing(tmp_path):
    tmp_path.chmod(0o700)
    record.write_record(tmp_path,make(),owner_uid=os.geteuid(),now=NOW)
    earlier='2026-12-03T11:59:59Z'
    value=record.make_record(request(),binding(),{},dict(state='none'),now=earlier)
    with pytest.raises(record.Unavailable):
        record.write_record(tmp_path,value,owner_uid=os.geteuid(),now=earlier)


def test_renamed_parent_during_publish_never_reports_success(tmp_path,monkeypatch):
    parent=tmp_path/'prep'; parent.mkdir(mode=0o700)
    moved=tmp_path/'detached'
    replace=record.os.replace
    def detach(*args,**kwargs):
        parent.rename(moved); parent.mkdir(mode=0o700)
        return replace(*args,**kwargs)
    monkeypatch.setattr(record.os,'replace',detach)
    with pytest.raises(record.Unavailable):
        record.write_record(parent,make(),owner_uid=os.geteuid(),now=NOW)
    assert not (parent/'8.0.json').exists()
    assert (moved/'8.0.json').exists()  # Publication is unknown, never silently retried.


def test_owned_public_receipt_parent_keeps_private_record(tmp_path):
    tmp_path.chmod(0o755)
    record.write_record(tmp_path,make(),owner_uid=os.geteuid(),now=NOW)
    assert record.read_record(tmp_path,owner_uid=os.geteuid(),now=NOW)==make(existing=record.read_record(tmp_path,owner_uid=os.geteuid(),now=NOW))
    assert (tmp_path/'8.0.json').stat().st_mode & 0o777==0o600


def test_actual_producer_timestamp_retained_exactly():
    backup=verified(); backup['completed_at']='2026-12-03T11:59:59.123456+00:00'
    value=record.make_record(request(),binding(),{},backup,now=NOW)
    assert value['backup']['completed_at']==backup['completed_at']
    assert record.validate_record(value,now=NOW)==value
