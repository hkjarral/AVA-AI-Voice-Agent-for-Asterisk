"""Bound selection and exact-tree update gate; no network or installed host required."""
import json
from pathlib import Path
from unittest.mock import Mock
import pytest
from fastapi import HTTPException
from services import upgrade_prep_gate as gate


def test_selection_mode_change_invalidates_generation_and_replay(tmp_path):
    first = gate.save_selection(tmp_path, {'schema_version':1,'mode':'main','ref':'main'})
    assert gate.load_selection(tmp_path) == first
    second = gate.save_selection(tmp_path, {'schema_version':1,'mode':'advanced','ref':'main'})
    assert gate.selection_digest(first) != gate.selection_digest(second)


@pytest.mark.parametrize('body', [
    {'schema_version':True,'mode':'main','ref':'main'},
    {'schema_version':1,'mode':'stable','ref':'main'},
    {'schema_version':1,'mode':'main','ref':'other'},
    {'schema_version':1,'mode':'advanced','ref':'main','commit':'a'*40},
])
def test_selection_closed_schema_rejects_target_assertions(body):
    with pytest.raises(HTTPException):gate.validate_selection(body)


def test_selection_refuses_symlink_without_touching_destination(tmp_path):
    target=tmp_path/'elsewhere'; target.mkdir()
    (tmp_path/'.agent').symlink_to(target, target_is_directory=True)
    with pytest.raises(HTTPException):
        gate.save_selection(tmp_path, {'schema_version':1,'mode':'main','ref':'main'})
    assert list(target.iterdir()) == []


def test_exact_target_reads_evidence_only_from_resolved_commit(monkeypatch, tmp_path):
    sha='a'*40
    resolver=Mock(return_value=sha)
    reads=[]
    def read(root, commit, path, maximum):
        reads.append((commit,path))
        return b'app=FastAPI(version="8.0.0")' if path=='admin_ui/backend/main.py' else b'{}'
    monkeypatch.setattr(gate,'read_tree_file',read)
    monkeypatch.setattr(gate,'has_8_tag',lambda root: True)
    value=gate.resolve_target(tmp_path, {'schema_version':1,'mode':'advanced','ref':'main'},resolver)
    resolver.assert_called_once_with('main')
    assert value['commit']==sha and value['version']=='8.0.0'
    assert reads==[(sha,'admin_ui/backend/main.py'),(sha,'updater/upgrade-readiness.json')]


def test_missing_8_tag_never_makes_target_ready(monkeypatch,tmp_path):
    monkeypatch.setattr(gate,'read_tree_file',lambda *a: b'app=FastAPI(version="8.0.0")')
    monkeypatch.setattr(gate,'has_8_tag',lambda root:False)
    value=gate.resolve_target(tmp_path,{'schema_version':1,'mode':'main','ref':'main'},lambda ref:'a'*40)
    assert value['readiness_raw'] is None


def test_helper_cli_version_metadata_is_bound_to_installed_source(monkeypatch):
    from api import system
    source = 'b'*40
    client=Mock()
    client.images.get.return_value.labels={'aava.updater.sha':source,'org.ava.cli.version':'7.7.6'}
    client.images.get.return_value.id='sha256:'+'d'*64
    monkeypatch.setattr(system.docker,'from_env',lambda **kw:client)
    assert gate.updater_cli_version(source)=='7.7.6'
    client.images.get.return_value.labels['org.ava.cli.version']='v7.7.6'
    assert gate.updater_cli_version(source)=='7.7.6'
    assert gate.updater_cli_version('c'*40) is None
    client.images.get.return_value.labels['org.ava.cli.version']='main'
    assert gate.updater_cli_version(source) is None


@pytest.mark.asyncio
async def test_major_gate_refuses_before_any_disconnected_helper_authority(tmp_path, monkeypatch):
    monkeypatch.setattr(gate, "source_version", lambda *a: "7.7.7")
    body={'ref':'main'}
    target=dict(state='resolved',ref='main',commit='a'*40,version='8.0.0',readiness_raw=None)
    with pytest.raises(HTTPException,match='Something changed'):
        await gate.admit_update(tmp_path,target,body)
    assert not (tmp_path/'data/upgrade-prep').exists()


def test_selection_parent_replacement_is_refused(tmp_path,monkeypatch):
    real=gate._selection_stable
    def changed(witnesses):
        real(witnesses)
        raise ValueError('synthetic directory race')
    monkeypatch.setattr(gate,'_selection_stable',changed)
    with pytest.raises(HTTPException):
        gate.save_selection(tmp_path,{'schema_version':1,'mode':'main','ref':'main'})
    assert gate.load_selection(tmp_path) is None


def test_pinned_helper_create_never_pulls_a_replacement_image():
    from api import system
    from docker.errors import ImageNotFound
    client=Mock()
    client.containers.create.side_effect=ImageNotFound('missing immutable helper')
    with pytest.raises(ImageNotFound):
        system._run_updater_container(client,'sha256:'+'a'*64,pinned=True,detach=True)
    client.containers.run.assert_not_called()
    client.images.pull.assert_not_called()


def test_pinned_helper_starts_the_exact_created_container():
    from api import system
    client=Mock()
    result=system._run_updater_container(client,'sha256:'+'a'*64,pinned=True,detach=True)
    assert result is client.containers.create.return_value
    client.containers.create.assert_called_once_with('sha256:'+'a'*64,detach=True)
    result.start.assert_called_once_with()
    client.containers.run.assert_not_called()


@pytest.mark.parametrize('value,expected',[('v8.0.0-rc1','8.0.0-rc1'),('8.0.0-alpha1','8.0.0-alpha1'),('8.0.0-beta2','8.0.0-beta2'),('8.0.0-dev',None),('8.0.0-rc01',None),('8.0.0-rc1+build',None)])
def test_source_helper_observed_prerelease_metadata_remains_source_bound(monkeypatch,value,expected):
    from api import system
    source='b'*40;client=Mock()
    client.images.get.return_value.labels={'aava.updater.sha':source,'org.ava.cli.version':value}
    client.images.get.return_value.id='sha256:'+'d'*64
    monkeypatch.setattr(system.docker,'from_env',lambda **kw:client)
    assert gate.updater_cli_version(source)==expected
    assert gate.source_helper('c'*40) is None
