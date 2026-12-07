# SPDX-License-Identifier: Elastic-2.0
"""The harness private state belongs to one declared persistent mount."""
import os
from pathlib import Path

import pytest

from ava_bot.harness import signing
from ava_bot.tests.harness.conftest import make_dirs


def mount(path, *, options='rw', filesystem='ext4'):
    return (Path(path), options.split(','), filesystem)


@pytest.fixture
def layout(tmp_path, monkeypatch):
    state, public, trust = make_dirs(tmp_path)
    monkeypatch.setattr(signing, 'PRIVATE_MOUNT', tmp_path, raising=False)
    monkeypatch.setattr(signing, '_mounts', lambda: [mount(tmp_path)], raising=False)
    return tmp_path, state, public, trust


def test_relocated_private_state_can_create_and_reopen_key(layout):
    root, state, public, _ = layout
    key = signing.AgentKey(state=state, public=public)
    assert key.ensure() == key.ensure() == key.fingerprint()


@pytest.mark.parametrize('kind', ['unmounted', 'readonly', 'tmpfs', 'nested_mount', 'outside', 'public', 'trust', 'symlink', 'mode', 'owner'])
def test_invalid_private_state_rejected_before_key_creation(layout, monkeypatch, kind):
    root, state, public, trust = layout
    if kind == 'unmounted':
        monkeypatch.setattr(signing, '_mounts', lambda: [])
    elif kind == 'readonly':
        monkeypatch.setattr(signing, '_mounts', lambda: [mount(root, options='ro')])
    elif kind == 'tmpfs':
        monkeypatch.setattr(signing, '_mounts', lambda: [mount(root, filesystem='tmpfs')])
    elif kind == 'nested_mount':
        monkeypatch.setattr(signing, '_mounts', lambda: [mount(root), mount(state)])
    elif kind == 'outside':
        monkeypatch.setattr(signing, 'PRIVATE_MOUNT', root / 'other')
        monkeypatch.setattr(signing, '_mounts', lambda: [mount(root / 'other')])
    elif kind in {'public', 'trust'}:
        parent = public if kind == 'public' else trust
        monkeypatch.setattr(signing, 'PUBLIC' if kind == 'public' else 'TRUST', parent)
        state = parent / 'private'
        state.mkdir(mode=0o700)
    elif kind == 'symlink':
        (root / 'alias').symlink_to(root, target_is_directory=True)
        state = root / 'alias' / 'state'
    elif kind == 'mode':
        state.chmod(0o755)
    elif kind == 'owner':
        monkeypatch.setattr(signing.os, 'geteuid', lambda: os.getuid() + 1)
    with pytest.raises(signing.AgentKeyError):
        signing.AgentKey(state=state, public=public).ensure()
    assert not (state / 'agent.key').exists()


def test_custom_state_does_not_bypass_mount_validation(tmp_path, monkeypatch):
    monkeypatch.setattr(signing, "_mounts", lambda: [])
    state, public, _ = make_dirs(tmp_path)
    with pytest.raises(signing.AgentKeyError):
        signing.AgentKey(state=state, public=public).ensure()
