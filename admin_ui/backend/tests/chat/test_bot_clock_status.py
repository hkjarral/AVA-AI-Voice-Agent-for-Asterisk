"""Typed local diagnostics never replace signed Health or authorization."""
import json
import os
import subprocess
import pytest
from services import bot_clock_status as clock
INSTALL='a'*32


def record(*,state='running',diagnostic=None,**changes):
    value={'version':1,'install_id':INSTALL,'observed_at':100,'channels':{'state':state}}
    if diagnostic:value['channels'].update(diagnostic)
    value.update(changes)
    return json.dumps(value).encode()


def clock_value(**changes):
    value=dict(reason='clock_moved_back',install_id=INSTALL,resume_at=130,observed_at=100)
    value.update(changes);return value


def signing_value(**changes):
    value=dict(reason='health_time_missing',repair='validated_marker',install_id=INSTALL,observed_at=100)
    value.update(changes);return value


def decode(raw,**changes):
    args=dict(now=105,verifier_started_ns=0);args.update(changes)
    return clock._decode(raw,INSTALL,**args)


@pytest.fixture
def public(tmp_path,monkeypatch):
    directory=tmp_path/'public';directory.mkdir(mode=0o755)
    monkeypatch.setattr(clock,'PUBLIC',directory);return directory


def test_shared_public_status_is_read_directly_without_docker(public,monkeypatch):
    def forbidden(*args,**kwargs):raise AssertionError('Docker/subprocess status reads are forbidden')
    monkeypatch.setattr(subprocess,'run',forbidden)
    (public/'status.json').write_bytes(record())
    assert clock.read(INSTALL,now=105,verifier_started_ns=0) is None
    assert clock.read(INSTALL,now=161,verifier_started_ns=0) is clock.UNAVAILABLE
    assert clock.read('b'*32,now=105,verifier_started_ns=0) is clock.UNAVAILABLE


def test_current_clock_record_folds_actual_verifier_start_and_rollback(public):
    (public/'status.json').write_bytes(record(diagnostic={'clock':clock_value()}))
    assert clock.read(INSTALL,now=105,verifier_started_ns=140_000_000_001)=={'reason':'clock_moved_back','resume_at':141}
    assert clock.read(INSTALL,now=90,verifier_started_ns=0) is clock.UNAVAILABLE


@pytest.mark.parametrize('changes',[dict(install_id='b'*32),dict(reason='raw secret'),dict(observed_at=0),
    dict(observed_at=200),dict(resume_at=True),dict(resume_at=0),dict(extra='secret')])
def test_untrusted_or_stale_clock_record_is_generic(changes):
    assert decode(record(diagnostic={'clock':clock_value(**changes)})) is clock.UNAVAILABLE


@pytest.mark.parametrize('reason,repair',[('health_time_missing','validated_marker'),
    ('health_time_missing','private_backup'),('health_time_corrupt','private_backup')])
def test_current_signing_reason_exposes_only_fixed_repair_enum(reason,repair):
    assert decode(record(state='backoff',diagnostic={'signing':signing_value(reason=reason,repair=repair)}))=={'reason':reason,'repair':repair}


@pytest.mark.parametrize('changes',[dict(install_id='b'*32),dict(observed_at=0),dict(observed_at=200),
    dict(reason='raw private text'),dict(repair='run arbitrary command'),dict(extra='secret'),
    dict(reason='health_time_corrupt',repair='validated_marker')])
def test_signing_reason_rejects_stale_or_untyped_metadata(changes):
    assert decode(record(diagnostic={'signing':signing_value(**changes)})) is clock.UNAVAILABLE


@pytest.mark.parametrize('changes',[dict(version=True),dict(version=2),dict(install_id='b'*32),
    dict(observed_at=True),dict(observed_at=44),dict(observed_at=111),dict(extra='secret'),dict(channels=[]),
    dict(channels={'state':'running','harness':{'reason':'private'}}),dict(channels={'state':'private'})])
def test_projection_envelope_is_versioned_fresh_current_and_allowlisted(changes):
    assert decode(record(**changes)) is clock.UNAVAILABLE


@pytest.mark.parametrize('state',['starting','backoff','stopped','off'])
def test_nonrunning_restart_or_stopped_status_is_not_ready(state):
    assert decode(record(state=state)) is clock.UNAVAILABLE


def test_malformed_and_mixed_diagnostic_is_never_healthy():
    for raw in (b'{}',b'not-json',b'\xff',b'[]',b'x'*(clock.LIMIT+1),
                record(diagnostic={'clock':clock_value(),'signing':signing_value()})):
        assert decode(raw) is clock.UNAVAILABLE


@pytest.mark.parametrize('kind',['missing','symlink','hardlink','fifo','directory','oversized','permissions','bad_json'])
def test_filesystem_failures_are_bounded_and_fail_closed(public,tmp_path,monkeypatch,kind):
    path=public/'status.json'
    if kind=='symlink':
        target=tmp_path/'target';target.write_bytes(record());path.symlink_to(target)
    elif kind=='hardlink':path.write_bytes(record());os.link(path,tmp_path/'linked')
    elif kind=='fifo':os.mkfifo(path,0o644)
    elif kind=='directory':path.mkdir()
    elif kind=='oversized':path.write_bytes(b'x'*(clock.LIMIT+1))
    elif kind=='permissions':path.write_bytes(record());path.chmod(0o666)
    elif kind=='bad_json':path.write_bytes(b'invalid')
    original=os.open
    def guarded(name,flags,*args,**kwargs):
        if name=='status.json':
            assert flags & os.O_NOFOLLOW and flags & os.O_NONBLOCK
        return original(name,flags,*args,**kwargs)
    monkeypatch.setattr(os,'open',guarded)
    assert clock.read(INSTALL,now=105,verifier_started_ns=0) is clock.UNAVAILABLE


def test_parent_symlink_or_untrusted_permissions_are_refused(public,tmp_path,monkeypatch):
    (public/'status.json').write_bytes(record())
    alias=tmp_path/'alias';alias.symlink_to(public,target_is_directory=True)
    monkeypatch.setattr(clock,'PUBLIC',alias)
    assert clock.read(INSTALL,now=105,verifier_started_ns=0) is clock.UNAVAILABLE
    monkeypatch.setattr(clock,'PUBLIC',public);public.chmod(0o777)
    assert clock.read(INSTALL,now=105,verifier_started_ns=0) is clock.UNAVAILABLE


def test_reader_has_no_stale_success_cache_after_stop_erase_or_reinstall(public):
    path=public/'status.json';path.write_bytes(record())
    assert clock.read(INSTALL,now=105,verifier_started_ns=0) is None
    path.write_bytes(record(state='stopped'))
    assert clock.read(INSTALL,now=105,verifier_started_ns=0) is clock.UNAVAILABLE
    path.unlink()
    assert clock.read(INSTALL,now=105,verifier_started_ns=0) is clock.UNAVAILABLE
    path.write_bytes(record(install_id='b'*32))
    assert clock.read(INSTALL,now=105,verifier_started_ns=0) is clock.UNAVAILABLE
