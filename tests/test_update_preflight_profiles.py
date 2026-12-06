"""Measured default CPU allowance follows resolved installed build selection."""
import importlib.util
import json
import hashlib
from pathlib import Path

import pytest

spec=importlib.util.spec_from_file_location('profile_probe',Path(__file__).resolve().parents[1]/'cli/internal/updatepreflight/probe.py')
p=importlib.util.module_from_spec(spec);spec.loader.exec_module(p)
ROOT=Path(__file__).resolve().parents[1]


@pytest.fixture
def profile(tmp_path,monkeypatch):
    (tmp_path/'.env').write_text('GPU_AVAILABLE=false\n')
    target='a'*40
    files={name:(ROOT/name).read_bytes() for name in p.MEASURED_CPU_INPUTS}
    # Exercise profile binding with a qualified synthetic target. Production's
    # measured hash allowlist intentionally rejects changed 8.x build inputs.
    monkeypatch.setattr(p,'MEASURED_CPU_INPUTS',{name:hashlib.sha256(data).hexdigest() for name,data in files.items()})
    monkeypatch.setattr(p,'profile_target_files',lambda *a:files)
    selection=dict(services=['ai_engine','admin_ui','local_ai_server'],default=True)
    state=dict(environment='GPU_AVAILABLE=false\n',build=dict(context=str(tmp_path/'local_ai_server'),dockerfile='Dockerfile',args=dict(p.DEFAULT_CPU_ARGS)))
    calls=[]
    def command(args,**kwargs):
        calls.append(args)
        if args[-2:]==['config','--environment']:return state['environment']
        if args[-3:]==['config','--format','json']:
            return json.dumps(dict(services=dict(local_ai_server=dict(build=state['build']))))
        raise AssertionError(args)
    monkeypatch.setattr(p,'command',command)
    return tmp_path,target,selection,state,calls


def test_default_cpu_uses_eight_gib_and_total_seventeen(profile):
    root,target,selection,_,calls=profile
    name=p.local_ai_build_profile(str(root),dict(OSType='linux',Architecture='x86_64'),target,selection)
    assert name=='default_cpu'
    required=p.requirements(['ai_engine','admin_ui','local_ai_server'],name)
    assert required['disk']==17*p.G
    assert [x for x in required['components'] if x['name']=='local_ai_server']==[dict(name='local_ai_server',bytes=8*p.G)]
    assert any('--project-directory' in a and str(root) in a for a in calls)


@pytest.mark.parametrize('case',['gpu','override','custom_args','optional','context','arm','unknown','unknown_target'])
def test_unmeasured_profiles_keep_sixteen(profile,monkeypatch,case):
    root,target,selection,state,_=profile;info=dict(OSType='linux',Architecture='x86_64')
    if case=='gpu':state['environment']='GPU_AVAILABLE=true\n'
    if case=='override':selection['default']=False
    if case=='custom_args':state['build']['args']['CUSTOM_BUILD']='1'
    if case=='optional':state['build']['args']['INCLUDE_MELOTTS']='true'
    if case=='context':state['build']['context']=str(root/'other')
    if case=='arm':info['Architecture']='aarch64'
    if case=='unknown':monkeypatch.setattr(p,'command',lambda *a,**kw:(_ for _ in ()).throw(p.Refusal('not available')))
    if case=='unknown_target':monkeypatch.setattr(p,'profile_target_files',lambda *a:{})
    name=p.local_ai_build_profile(str(root),info,target,selection)
    assert name=='unmeasured'
    assert p.requirements(['ai_engine','admin_ui','local_ai_server'],name)['disk']==25*p.G


def test_installed_selection_follows_labels_not_unqualified_env(monkeypatch):
    labels={'com.docker.compose.project.working_dir':'/host/root','com.docker.compose.project.config_files':'/host/root/docker-compose.yml','com.docker.compose.project.environment_file':'/host/root/.env','com.docker.compose.project':'fixture'}
    rows=[dict(Config=dict(Labels={**labels,'com.docker.compose.service':s})) for s in ['admin_ui','ai_engine','local_ai_server']]
    monkeypatch.setattr(p,'command',lambda a,**k:'a'*64 if a[1]=='ps' else json.dumps(rows))
    selection=p.installed_build_selection('/host/root')
    assert selection==dict(default=True,services=['ai_engine','admin_ui','local_ai_server'],observed=True)
    rows[2]['Config']['Labels']['com.docker.compose.project.config_files']+=',/host/root/docker-compose.gpu.yml'
    assert p.installed_build_selection('/host/root')['default'] is False


def test_real_docker_inspect_newline_objects_are_supported(monkeypatch):
    labels={'com.docker.compose.project.working_dir':'/host/root','com.docker.compose.project.config_files':'/host/root/docker-compose.yml','com.docker.compose.project.environment_file':'/host/root/.env','com.docker.compose.project':'fixture'}
    raw='\n'.join(json.dumps({**labels,'com.docker.compose.service':s}) for s in ['admin_ui','ai_engine','local_ai_server'])
    monkeypatch.setattr(p,'command',lambda a,**k:'a'*12+'\n'+'b'*12+'\n'+'c'*12 if a[1]=='ps' else raw)
    assert p.installed_build_selection('/host/root')==dict(default=True,services=['ai_engine','admin_ui','local_ai_server'],observed=True)


def test_assessment_failure_retains_safe_capacity(monkeypatch):
    monkeypatch.setattr(p,'check_builder',lambda:None)
    monkeypatch.setattr(p,'command',lambda *a,**k:json.dumps(dict(Driver='overlay2')))
    monkeypatch.setattr(p,'measure_local',lambda *a:dict(docker_free=0,project_free=40*p.G))
    with pytest.raises(p.Refusal) as error:p.run('/unused',['ai_engine'])
    assert error.value.measured['capacity']['build_required_bytes']==5*p.G
    assert set(error.value.measured)=={'capacity','warnings'}


def test_installed_mode_includes_only_observed_optional_service(monkeypatch):
    monkeypatch.setattr(p,'check_builder',lambda:None)
    monkeypatch.setattr(p,'command',lambda *a,**k:json.dumps(dict(Driver='overlay2')))
    monkeypatch.setattr(p,'measure_local',lambda *a:dict(docker_free=40*p.G,project_free=40*p.G))
    monkeypatch.setattr(p,'check_spool',lambda *a:None)
    monkeypatch.setattr(p,'installed_build_selection',lambda *a:dict(default=True,services=['ai_engine','admin_ui'],observed=True))
    result=p.run('/unused',['installed'])
    assert result['capacity']['selected_services']==['admin_ui','ai_engine']
    assert result['capacity']['local_ai_profile']=='not_selected'


def test_profile_environment_changed_during_render_stays_unmeasured(profile,monkeypatch):
    root,target,selection,state,_=profile
    original=p.command
    def changed(args,**kwargs):
        value=original(args,**kwargs)
        if args[-3:]==['config','--format','json']:
            (root/'.env').write_text('GPU_AVAILABLE=true\n')
        return value
    monkeypatch.setattr(p,'command',changed)
    assert p.local_ai_build_profile(str(root),dict(OSType='linux',Architecture='x86_64'),target,selection)=='unmeasured'


def test_changed_release_build_inputs_keep_unmeasured_allowance(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("GPU_AVAILABLE=false\n")
    monkeypatch.setattr(p, "profile_target_files", lambda *a: {name: b"different target build input" for name in p.MEASURED_CPU_INPUTS})
    assert p.local_ai_build_profile(str(tmp_path), dict(OSType="linux", Architecture="amd64"), "a" * 40, dict(default=True)) == "unmeasured"
