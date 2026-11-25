"""Synthetic pre-Docker23 overlay proof: no host root/PID/socket inside helper."""
import importlib.util
import io
import json
from pathlib import Path
from types import SimpleNamespace
import pytest

spec=importlib.util.spec_from_file_location('legacy_preflight',Path(__file__).resolve().parents[1]/'cli/internal/updatepreflight/probe.py')
p=importlib.util.module_from_spec(spec);spec.loader.exec_module(p)
CID='c'*64
IMAGE='sha256:'+'a'*64
LAYER='b'*64
UPPER='/var/lib/docker/overlay2/'+LAYER+'/diff'


def test_missing_buildx_is_distinct_and_has_same_environment_install_step(monkeypatch):
    monkeypatch.setattr(p.subprocess,'run',lambda *a,**kw:SimpleNamespace(returncode=1,stdout='',stderr="docker: 'buildx' is not a docker command."))
    with pytest.raises(p.Refusal,match='Buildx is missing') as failure:p.check_builder()
    assert 'docker-buildx-plugin' in str(failure.value) and 'container' in str(failure.value)


@pytest.mark.parametrize('change',['none','hostname','upper','driver','device','missing-upper'])
def test_overlay_helper_matches_immutable_identity_and_exact_root_mount(monkeypatch,change):
    metadata={'container_id':CID,'upper_dir':UPPER,'docker_root':'/var/lib/docker','driver':'overlay2'}
    mount='12 1 0:42 / / ro - overlay overlay rw,lowerdir=/x,upperdir='+UPPER+',workdir=/work\n'
    if change=='upper':mount=mount.replace(UPPER,UPPER+'-other')
    if change=='driver':mount=mount.replace(' - overlay ',' - tmpfs ')
    if change=='missing-upper':mount='12 1 0:42 / / ro - overlay overlay rw,lowerdir=/x\n'
    def opened(path,*a,**kw):
        if path=='/etc/hostname':return io.StringIO('d'*12 if change=='hostname' else CID[:12])
        if path=='/proc/self/mountinfo':return io.StringIO(mount)
        raise AssertionError('unexpected host read '+str(path))
    monkeypatch.setattr('builtins.open',opened)
    monkeypatch.setattr(p.os,'stat',lambda path,**kw:SimpleNamespace(st_dev=p.os.makedev(0,43 if change=='device' else 42),st_uid=1000,st_gid=1000))
    monkeypatch.setattr(p,'memory',lambda path:{'MemTotal':8*p.G,'MemAvailable':6*p.G,'SwapFree':2*p.G})
    monkeypatch.setattr(p,'free',lambda path:20*p.G)
    monkeypatch.setattr(p.os.path,'isdir',lambda path:True)
    if change=='none':
        result=p.measure_overlay(metadata)
        assert result['verified_container']==CID and result['shared_capacity_unknown'] is True
        assert result['same_filesystem'] is None
    else:
        with pytest.raises(p.Refusal):p.measure_overlay(metadata)


def test_legacy_web_inspects_owned_helper_and_never_mounts_docker_root(monkeypatch):
    calls=[]
    admin={'Id':'e'*64,'Image':IMAGE,'Config':{'Labels':{'com.docker.compose.service':'admin_ui'}},'Mounts':[{'Source':'/install','Destination':'/app/project'}]}
    info={'DockerRootDir':'/var/lib/docker','ID':'legacy-daemon','Driver':'overlay2','ServerVersion':'20.10.24'}
    def command(args,timeout=12,**kw):
        calls.append((args,kw))
        if args[:2]==['docker','inspect']:
            if args[-1]=='admin_ui':return json.dumps([admin])
            return json.dumps([{'Id':CID,'Image':IMAGE,'Config':{'Hostname':CID[:12]},'GraphDriver':{'Name':'overlay2','Data':{'UpperDir':UPPER}}}])
        if args[:2]==['docker','create']:return CID+'\n'
        if args[:2]==['docker','start']:
            assert json.loads(kw['input'])['upper_dir']==UPPER
            return json.dumps({'verified_container':CID,'identity_method':'overlay_mount','project_uid':1000,'project_gid':1000,'spool_exists':True,'shared_capacity_unknown':True,'docker_free':20*p.G,'project_free':20*p.G,'mem_total':8*p.G,'mem_available':6*p.G,'swap_free':2*p.G})
        if args[:2]==['docker','info']:return json.dumps(info)
        return '{}'
    monkeypatch.setattr(p,'command',command)
    monkeypatch.setenv('HOSTNAME','e'*12)
    monkeypatch.setattr(p.os,'getuid',lambda:1000)
    result=p.measure_web(info,'/install')
    assert result['identity_method']=='overlay_mount'
    assert any(args[:2]==['docker','rm'] and args[-1]==CID for args,_ in calls)
    mounts=[args[i+1] for args,_ in calls for i,value in enumerate(args) if value=='--mount']
    assert not any('src=/var/lib/docker' in mount or 'dst=/sentinel' in mount for mount in mounts)
    assert not any('--pid=host' in args or '--privileged' in args for args,_ in calls)


@pytest.mark.parametrize('issue',['current-admin','helper-image','graph-metadata','changed-daemon'])
def test_legacy_unknown_identity_refuses_without_host_mount_or_start_guess(monkeypatch,issue):
    calls=[]
    admin={'Id':'e'*64,'Image':IMAGE,'Config':{'Labels':{'com.docker.compose.service':'admin_ui'}},'Mounts':[{'Source':'/install','Destination':'/app/project'}]}
    info={'DockerRootDir':'/var/lib/docker','ID':'legacy-daemon','Driver':'overlay2','ServerVersion':'20.10.24'}
    def command(args,**kw):
        calls.append(args)
        if args[:2]==['docker','inspect']:
            if args[-1]=='admin_ui':return json.dumps([admin])
            return json.dumps([{'Id':CID,'Image':'sha256:'+'f'*64 if issue=='helper-image' else IMAGE,'Config':{'Hostname':CID[:12]},'GraphDriver':None if issue=='graph-metadata' else {'Name':'overlay2','Data':{'UpperDir':UPPER}}}])
        if args[:2]==['docker','create']:return CID
        if args[:2]==['docker','start']:return json.dumps({'verified_container':CID,'identity_method':'overlay_mount'})
        if args[:2]==['docker','info']:return json.dumps({**info,'ID':'changed'})
        return '{}'
    monkeypatch.setattr(p,'command',command)
    monkeypatch.setenv('HOSTNAME','f'*12 if issue=='current-admin' else 'e'*12)
    with pytest.raises(p.Refusal,match='agent update-preflight'):p.measure_web(info,'/install')
    if issue!='changed-daemon':assert not any(args[:2]==['docker','start'] for args in calls)
    if issue!='current-admin':assert ['docker','rm','--force',CID] in calls


def test_web_refusal_runs_once_and_never_substitutes_local_filesystem(monkeypatch):
    monkeypatch.setenv('AAVA_PREFLIGHT_WEB','1')
    monkeypatch.setattr(p,'check_builder',lambda:None)
    monkeypatch.setattr(p,'command',lambda *a,**kw:'{"Driver":"overlay2"}')
    calls=[]
    def refused(*a):calls.append(True);raise p.Refusal('specific identity refusal')
    monkeypatch.setattr(p,'measure_web',refused)
    monkeypatch.setattr(p,'measure_local',lambda *a:pytest.fail('never Admin root filesystem'))
    with pytest.raises(p.Refusal,match='specific identity refusal'):p.run('/install',[])
    assert calls==[True]


def test_unknown_backing_disk_charges_both_allowances(monkeypatch):
    monkeypatch.setenv('AAVA_PREFLIGHT_WEB','1')
    monkeypatch.setattr(p,'check_builder',lambda:None)
    monkeypatch.setattr(p,'command',lambda *a,**kw:'{"Driver":"overlay2"}')
    monkeypatch.setattr(p,'measure_web',lambda *a:{'shared_capacity_unknown':True,'snapshot_required':3*p.G})
    seen=[];monkeypatch.setattr(p,'assess',lambda required,measured:seen.append(required['disk']))
    p.run('/install',['ai_engine'])
    assert seen==[11*p.G]
