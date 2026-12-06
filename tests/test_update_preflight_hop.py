"""Exact commit policy, independent measurements, and filesystem accounting."""
import importlib.util
import subprocess
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location('hop_probe', Path(__file__).resolve().parents[1] / 'cli/internal/updatepreflight/probe.py')
p = importlib.util.module_from_spec(spec)
spec.loader.exec_module(p)


def git(root, *args):
    return subprocess.check_output(['git', '-C', str(root), *args], text=True).strip()


@pytest.fixture
def versions(tmp_path):
    git(tmp_path, 'init', '-q')
    git(tmp_path, 'config', 'user.name', 'Fixture')
    git(tmp_path, 'config', 'user.email', 'fixture@example.invalid')
    path = tmp_path / 'admin_ui/backend/main.py'
    path.parent.mkdir(parents=True)
    commits = {}
    for version in ['7.7.5', '7.7.6', '7.7.7', '7.7.12', '8.0.0']:
        if version == '8.0.0':
            path.write_text('from src import __version__\napp = FastAPI(version=__version__)\n')
            metadata = tmp_path / 'src/__init__.py'
            metadata.parent.mkdir(exist_ok=True)
            metadata.write_text('__version__ = "8.0.0"\n')
        else:
            path.write_text(f'app = FastAPI(version="{version}")\n')
        git(tmp_path, 'add', '.')
        git(tmp_path, 'commit', '-qm', version)
        commits[version] = git(tmp_path, 'rev-parse', 'HEAD')
    git(tmp_path, 'checkout', '-q', commits['7.7.5'])
    return tmp_path, commits


@pytest.mark.parametrize('source,target,expected', [
    ('7.7.5','7.7.6',True),('7.7.5','7.7.7',True),('7.7.5','7.7.12',True),
    ('7.7.5','7.7.5',False),('7.7.5','8.0.0',False),('7.7.6','7.7.6',False),
])
def test_hop_requires_actual_current_source_and_stepping_stone_target(versions, source, target, expected):
    root, commits = versions
    assert p.stepping_stone_hop(str(root), commits[source], commits[target]) is expected
    assert p.stepping_stone_hop(str(root), commits['7.7.5'], 'release/7.7') is False
    assert p.stepping_stone_hop(str(root), None, commits[target]) is False


def test_hop_accepts_non_tag_source_but_binds_its_actual_commit(versions):
    root, commits = versions
    git(root, 'tag', 'v7.7.5', commits['7.7.5'])
    git(root, 'checkout', '-qb', 'development-source')
    for index in range(12):
        (root / 'development.txt').write_text(str(index))
        git(root, 'add', 'development.txt')
        git(root, 'commit', '-qm', 'Development change')
    source = git(root, 'rev-parse', 'HEAD')
    assert git(root, 'rev-list', '--count', 'v7.7.5..HEAD') == '12'
    assert git(root, 'describe', '--tags', '--abbrev=0') == 'v7.7.5'
    assert p.stepping_stone_hop(str(root), source, commits['7.7.6']) is True
    assert p.stepping_stone_hop(str(root), commits['7.7.5'], commits['7.7.6']) is False
    assert p.stepping_stone_hop(str(root), source, commits['8.0.0']) is False


def test_external_low_space_never_becomes_warning():
    measured = dict(docker_free=40*p.G,project_free=40*p.G,external_stores=[dict(device=123,free=5*p.G,mount_point='/var')])
    with pytest.raises(p.Refusal, match='/var') as failure:
        p.assess(p.requirements(['ai_engine','admin_ui','local_ai_server']), measured)
    assert '25 GiB' in str(failure.value)
    assert 'relocat' not in str(failure.value)
    assert 'Grow the filesystem that holds /var/lib' in str(failure.value)
    assert 'Do not move a live store' in str(failure.value)


def test_budget_components_and_shared_backup_are_explicit():
    required=p.requirements(['ai_engine','admin_ui'])
    measured=dict(docker_free=40*p.G,project_free=40*p.G,snapshot_required=3*p.G,same_filesystem=True,docker_device=1,project_device=1,external_stores=[dict(device=1,free=40*p.G,mount_point='/')])
    report=p.capacity_report(required,measured)
    assert report['build_required_bytes']==9*p.G
    assert report['backup_required_bytes']==3*p.G
    assert sum(x['bytes'] for x in report['components'])==9*p.G
    assert report['filesystems'][-1]['required_bytes']==12*p.G


@pytest.mark.parametrize('target,preliminary,allowed', [('7.7.6',False,True),('7.7.7',False,True),('8.0.0',False,False),(None,False,False),(None,True,True)])
def test_unavailable_proof_is_hop_bound_and_measurements_survive(versions, monkeypatch, target, preliminary, allowed):
    root, commits=versions
    monkeypatch.setenv('AAVA_PREFLIGHT_WEB','1')
    monkeypatch.setenv('PROJECT_ROOT',str(root))
    monkeypatch.setattr(p,'check_builder',lambda:None)
    info=dict(ServerVersion='29.0.0',Driver='overlayfs',DriverStatus=[['driver-type','io.containerd.snapshotter.v1']],Containerd=dict(Address='/run/containerd/containerd.sock'))
    monkeypatch.setattr(p,'command',lambda *a,**kw:p.json.dumps(info))
    observed=[]
    def measure(*args):
        observed.append(p._allow_unverified_external.get())
        return dict(docker_free=40*p.G,project_free=40*p.G,snapshot_required=2*p.G)
    monkeypatch.setattr(p,'measure_web',measure)
    args=(str(root),['ai_engine'],commits['7.7.5'],commits.get(target),preliminary)
    if allowed:
        result=p.run(*args)
        assert result['docker_free']==40*p.G
        assert result['warnings'] and result['capacity']['external_verified'] is False
        assert ('preliminary' in result['warnings'][0]) is preliminary
    elif target == '8.0.0':
        with pytest.raises(p.Refusal, match='Update to 7.7.7 first'):
            p.run(*args)
        assert observed == []
        return
    else:
        with pytest.raises(p.ExternalEvidenceUnavailable,match='fetch `cli/internal/updatepreflight/probe.py` from the target release ref.*--prepare-external-storage'):
            p.run(*args)
    assert observed==[allowed]
    assert p._allow_unverified_external.get() is False


@pytest.mark.parametrize('field', ['docker_free','project_free'])
def test_preliminary_does_not_hide_known_base_insufficiency(monkeypatch, field):
    monkeypatch.setattr(p,'check_builder',lambda:None)
    monkeypatch.setattr(p,'command',lambda *a,**kw:p.json.dumps(dict(Driver='overlay2')))
    measured=dict(docker_free=40*p.G,project_free=40*p.G,snapshot_required=2*p.G)
    measured[field]=0
    monkeypatch.setattr(p,'measure_local',lambda *a:measured)
    monkeypatch.setattr(p,'check_spool',lambda *a:None)
    with pytest.raises(p.Refusal,match='GiB'):
        p.run('/unused',['ai_engine'],preliminary=True)


def test_verified_external_insufficiency_blocks_preliminary(monkeypatch):
    monkeypatch.setattr(p,'check_builder',lambda:None)
    monkeypatch.setattr(p,'command',lambda *a,**kw:p.json.dumps(dict(Driver='overlay2')))
    measured=dict(docker_free=40*p.G,project_free=40*p.G,external_stores=[dict(device=5,free=p.G,mount_point='/var')])
    monkeypatch.setattr(p,'measure_local',lambda *a:measured)
    with pytest.raises(p.Refusal,match='/var'):
        p.run('/unused',['ai_engine'],preliminary=True)


def test_changed_source_does_not_inherit_hop_exemption(versions,monkeypatch):
    root,commits=versions
    original=p._run
    def changed(*args):
        git(root,'checkout','-q',commits['8.0.0'])
        return {'warnings':['unverified']}
    monkeypatch.setattr(p,'_run',changed)
    with pytest.raises(p.Refusal,match='source changed'):
        p.run(str(root),[],commits['7.7.5'],commits['7.7.6'])


@pytest.mark.parametrize('base_fails',[False,True])
def test_web_missing_proof_remeasures_base_and_does_not_mask_base_failure(monkeypatch,base_fails):
    root='/install'
    uid,gid=p.os.getuid(),p.os.getgid()
    info=dict(ServerVersion='29.0.0',ID='daemon',DockerRootDir='/docker',Containerd=dict(Address='/run/containerd/containerd.sock'))
    phases=[]
    def command(args,**kwargs):
        if args[:2]==['docker','inspect']:
            return p.json.dumps([dict(Image='sha256:'+'a'*64,Config=dict(Labels={'com.docker.compose.service':'admin_ui'},Env=['PROJECT_ROOT=/app/project']),Mounts=[dict(Source=root,Destination='/app/project')])])
        mode=args[args.index('--helper')+1]
        assert '--interactive' in args
        assert max(map(len,args)) < 1024
        assert isinstance(kwargs.get('input'),str) and 'class Refusal' in kwargs['input']
        phases.append(mode)
        if mode=='storage-discover':
            raise p.Refusal('external evidence mount unavailable')
        if mode=='measure':
            assert not any(x.startswith('type=bind,') and 'dst=/evidence' in x for x in args)
            if base_fails:
                raise p.Refusal('base identity mismatch')
            return p.json.dumps(dict(project_uid=uid,project_gid=gid,spool_exists=True,docker_free=40*p.G,project_free=40*p.G,external_stores=[]))
        return '{}'
    monkeypatch.setattr(p,'command',command)
    token=p._allow_unverified_external.set(True)
    try:
        if base_fails:
            with pytest.raises(p.Refusal,match='base identity mismatch'):
                p.measure_web(info,root)
            assert phases==['storage-discover','measure']
        else:
            assert p.measure_web(info,root)['docker_free']==40*p.G
            assert phases==['storage-discover','measure','spool','spool-only']
    finally:
        p._allow_unverified_external.reset(token)


def test_web_git_identity_uses_mapped_checkout_not_host_path(versions,monkeypatch):
    root,commits=versions
    monkeypatch.setenv('AAVA_PREFLIGHT_WEB','1')
    monkeypatch.setenv('PROJECT_ROOT',str(root))
    monkeypatch.setattr(p,'check_builder',lambda:None)
    info=dict(ServerVersion='29.0.0',Driver='overlayfs',DriverStatus=[['driver-type','io.containerd.snapshotter.v1']],Containerd=dict(Address='/run/containerd/containerd.sock'))
    monkeypatch.setattr(p,'command',lambda *a,**kw:p.json.dumps(info))
    seen=[]
    def measure(info,project):
        # The actual helper independently checks the inspected Admin bind source
        # against this host path; Git reads its different in-container target.
        seen.append(project)
        assert p._allow_unverified_external.get()
        return dict(docker_free=40*p.G,project_free=40*p.G)
    monkeypatch.setattr(p,'measure_web',measure)
    result=p.run('/host-only/installation',[],commits['7.7.5'],commits['7.7.6'])
    assert seen==['/host-only/installation']
    assert result['warnings']


def test_measured_engine_reduction_retains_unmeasured_local_profile_allowance():
    budget=p.requirements(['ai_engine','admin_ui','local_ai_server'])
    assert budget['disk']==25*p.G
    assert {x['name']:x['bytes']//p.G for x in budget['components']}==dict(build_headroom=2,ai_engine=3,admin_ui=4,local_ai_server=16)


@pytest.mark.parametrize("source,allowed", [("7.7.5", False), ("7.7.6", False), ("7.7.7", True), ("8.0.0", True)])
def test_major_floor_refuses_before_measurement_and_points_to_777(versions, monkeypatch, source, allowed):
    root, commits = versions
    measured = []
    monkeypatch.setattr(p, "_run", lambda *args: measured.append(True) or {})
    if allowed:
        p.run(str(root), [], commits[source], commits["8.0.0"])
        assert measured == [True]
    else:
        with pytest.raises(p.Refusal, match="Update to 7.7.7 first") as error:
            p.run(str(root), [], commits[source], commits["8.0.0"])
        assert "agent update --ref v7.7.7" in str(error.value)
        assert measured == []


def test_imported_version_is_read_from_the_same_immutable_commit(versions):
    root, commits = versions
    (root / 'src').mkdir(exist_ok=True)
    (root / 'src/__init__.py').write_text('__version__ = "9.0.0"\n')
    assert p.committed_version(str(root), commits['8.0.0']) == '8.0.0'


@pytest.mark.parametrize('main,metadata', [
    ('app = FastAPI(version=__version__)','__version__ = "8.0.0"'),
    ('from src import __version__\napp = FastAPI(version=__version__)','__version__ = compute_version()'),
    ('from src import __version__\napp = FastAPI(version=__version__)','__version__ = "8.0.0"\n__version__ = "9.0.0"'),
    ('from src import __version__\n__version__="9.0.0"\napp = FastAPI(version=__version__)','__version__ = "8.0.0"'),
])
def test_imported_version_refuses_missing_ambiguous_or_executable_metadata(main, metadata):
    with pytest.raises(ValueError):
        p.declared_version(main, lambda: metadata)
