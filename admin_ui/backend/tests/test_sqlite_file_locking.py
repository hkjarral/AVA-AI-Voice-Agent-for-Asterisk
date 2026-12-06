"""Secure SQLite setup must not release another thread's live writer lock."""
import os
from pathlib import Path
import stat

import pytest

import auth
from services.accounts import AccountStore
from sqlite_lock_probe import account_probe, passed


@pytest.mark.parametrize('mode', [0o600, 0o644])
def test_concurrent_account_constructor_preserves_writer_exclusion(tmp_path, monkeypatch, mode):
    monkeypatch.setattr(auth, 'USERS_PATH', str(tmp_path / 'absent-users.json'))
    result = account_probe(tmp_path / 'private', mode)
    assert passed(result), result


def test_private_sqlite_file_creation_and_existing_mode_tightening(tmp_path):
    from services.sqlite_files import ensure_private_database
    path = tmp_path / 'synthetic.db'
    ensure_private_database(path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    path.write_bytes(b'synthetic existing database bytes')
    os.chmod(path, 0o644)
    ensure_private_database(path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert path.read_bytes() == b'synthetic existing database bytes'


@pytest.mark.parametrize('kind', ['symlink', 'directory', 'fifo'])
def test_nonregular_database_paths_are_refused_without_changing_targets(tmp_path, kind):
    from services.sqlite_files import ensure_private_database
    path = tmp_path / 'synthetic.db'
    target = tmp_path / 'target'
    target.write_bytes(b'synthetic untouched target')
    os.chmod(target, 0o644)
    if kind == 'symlink':
        path.symlink_to(target)
    elif kind == 'directory':
        path.mkdir()
    else:
        os.mkfifo(path)
    before = path.lstat().st_mode
    with pytest.raises(OSError):
        ensure_private_database(path)
    assert path.lstat().st_mode == before
    assert target.read_bytes() == b'synthetic untouched target'
    assert stat.S_IMODE(target.stat().st_mode) == 0o644


def test_account_store_still_refuses_symlink_before_sqlite_open(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, 'USERS_PATH', str(tmp_path / 'absent-users.json'))
    real = tmp_path / 'real.db'
    AccountStore(real)
    before = real.read_bytes()
    link = tmp_path / 'linked.db'
    link.symlink_to(real)
    with pytest.raises(OSError):
        AccountStore(link)
    assert real.read_bytes() == before


def test_evaluation_record_does_not_reopen_existing_inode_or_tighten_its_mode(tmp_path, monkeypatch):
    from assistant import gate
    path = tmp_path / 'model-evaluations.db'
    monkeypatch.setattr(gate, '_path', lambda: path)
    result = {'provider': 'synthetic_llm', 'model': 'synthetic-model'}
    gate.record(result, 'a' * 64)
    os.chmod(path, 0o640)
    original = os.open
    def create_only(value, flags, *args, **kwargs):
        if Path(value) == path:
            assert flags & os.O_EXCL, 'an existing live SQLite inode must never be raw-opened'
        return original(value, flags, *args, **kwargs)
    monkeypatch.setattr(os, 'open', create_only)
    gate.record(result, 'a' * 64)
    assert stat.S_IMODE(path.stat().st_mode) == 0o640


def test_login_origin_record_does_not_reopen_existing_inode_or_tighten_its_mode(tmp_path, monkeypatch):
    from services import login_throttle
    path = tmp_path / 'login_origins.db'
    login_throttle.remember_login_origin(path, 'synthetic-user', '127.0.0.1', now=100)
    os.chmod(path, 0o640)
    original = os.open
    def create_only(value, flags, *args, **kwargs):
        if Path(value) == path:
            assert flags & os.O_EXCL, 'an existing live SQLite inode must never be raw-opened'
        return original(value, flags, *args, **kwargs)
    monkeypatch.setattr(os, 'open', create_only)
    login_throttle.remember_login_origin(path, 'synthetic-user', '127.0.0.1', now=101)
    assert login_throttle.known_login_origin(path, 'synthetic-user', '127.0.0.1', now=102)
    assert stat.S_IMODE(path.stat().st_mode) == 0o640
