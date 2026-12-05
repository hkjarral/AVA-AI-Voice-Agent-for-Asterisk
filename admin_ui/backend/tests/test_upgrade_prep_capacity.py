"""Capacity is bounded display evidence, including measured refusals."""
import json
from unittest.mock import Mock
import pytest
from fastapi import HTTPException

def measured():
    return dict(capacity=dict(components=[dict(name='build_headroom',bytes=2),dict(name='ai_engine',bytes=3)],
        build_required_bytes=5,backup_required_bytes=2,external_verified=True,
        allowance_scope='Conservative allowance for selected Engine/Admin builds.',
        filesystems=[dict(kind='containerd',mount_point='/srv/containerd',available_bytes=1,required_bytes=7,backup_bytes=2)],
        internal_secret='must-not-escape'),warnings=['Capacity is unknown, not sufficient.'],daemon_id='must-not-escape')

def test_capacity_projection_exposes_only_requested_figures():
    from services.upgrade_prep_capacity import project
    value=project(measured())
    assert value['capacity']['filesystems'][0]==dict(kind='containerd',mount_point='/srv/containerd',available_bytes=1,required_bytes=7,backup_bytes=2)
    assert value['capacity']['components'][1]==dict(name='ai_engine',bytes=3)
    assert 'must-not-escape' not in json.dumps(value)

@pytest.mark.parametrize('fault',['amount_bool','negative','oversized_mount','control_mount','unknown_component','too_many_rows','unknown_kind','oversized_warning','list_component','dict_component','list_kind'])
def test_malformed_capacity_is_not_a_public_report(fault):
    from services.upgrade_prep_capacity import project
    value=measured();capacity=value['capacity']
    if fault=='amount_bool':capacity['build_required_bytes']=True
    elif fault=='negative':capacity['filesystems'][0]['required_bytes']=-1
    elif fault=='oversized_mount':capacity['filesystems'][0]['mount_point']='x'*1025
    elif fault=='control_mount':capacity['filesystems'][0]['mount_point']='/a\nb'
    elif fault=='unknown_component':capacity['components'][0]['name']='private-name'
    elif fault=='too_many_rows':capacity['filesystems']*=9
    elif fault=='unknown_kind':capacity['filesystems'][0]['kind']='private-kind'
    elif fault=='list_component':capacity['components'][0]['name']=[]
    elif fault=='dict_component':capacity['components'][0]['name']={}
    elif fault=='list_kind':capacity['filesystems'][0]['kind']=[]
    else:value['warnings']=['x'*2049]
    assert project(value) is None

def test_probe_refusal_preserves_capacity_without_allowing_the_check(monkeypatch):
    from services import update_preflight as policy
    response=Mock(returncode=2,stdout=json.dumps(dict(ok=False,detail='Measured storage is insufficient',measured=measured())))
    monkeypatch.setattr(policy.subprocess,'run',lambda *args,**kwargs:response)
    with pytest.raises(HTTPException) as failed:policy._probe('/synthetic/install',('installed',))
    assert failed.value.status_code==409
    assert failed.value.resource_preflight['capacity']['filesystems'][0]['required_bytes']==7
    assert 'must-not-escape' not in json.dumps(failed.value.resource_preflight)
