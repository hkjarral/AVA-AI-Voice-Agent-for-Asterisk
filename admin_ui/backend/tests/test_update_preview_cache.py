"""Only successful forecast measurements may be reused; writes always run fresh."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import HTTPException
from services import update_preflight as p


@pytest.fixture
def cache(monkeypatch):
    p.invalidate()
    now=[100.0]
    monkeypatch.setattr(p,'_clock',lambda:now[0])
    monkeypatch.setattr(p,'_measurement_key',lambda host,services,context:(host,tuple(sorted(services)),tuple(context)))
    measurements=Mock(return_value={'docker_free':40*1024**3,'project_free':40*1024**3})
    monkeypatch.setattr(p,'_probe',measurements)
    return now,measurements


def test_preview_is_bounded_to_sixty_seconds_and_copies_data(cache):
    now,measurements=cache
    first=p.preview('/install',['ai_engine'])
    first['docker_free']=0
    now[0]+=59.999
    assert p.preview('/install',['ai_engine'])['docker_free']>0
    assert measurements.call_count==1
    now[0]+=0.001
    p.preview('/install',['ai_engine'])
    assert measurements.call_count==2
    now[0]-=1
    p.preview('/install',['ai_engine'])
    assert measurements.call_count==3


@pytest.mark.parametrize('change',['host','services','context'])
def test_different_project_set_or_plan_context_does_not_reuse(cache,change):
    _,measurements=cache
    p.preview('/install',['ai_engine'],context=('main',))
    p.preview('/other' if change=='host' else '/install', ['admin_ui'] if change=='services' else ['ai_engine'],context=('stable',) if change=='context' else ('main',))
    assert measurements.call_count==2


def test_every_write_is_fresh_and_invalidates_preview(cache):
    _,measurements=cache
    p.preview('/install')
    p.check('/install');p.check('/install')
    assert measurements.call_count==3
    p.preview('/install')
    assert measurements.call_count==4


def test_refusals_are_never_cached_and_slow_results_are_not_reused(cache):
    now,measurements=cache
    measurements.side_effect=HTTPException(409,'synthetic refusal')
    for _ in range(2):
        with pytest.raises(HTTPException):p.preview('/install')
    assert measurements.call_count==2
    def slow(*args):
        now[0]+=61
        return {'docker_free':40*1024**3}
    measurements.side_effect=slow
    for _ in range(2):
        with pytest.raises(HTTPException):p.preview('/install')
    assert measurements.call_count==4


def test_matching_concurrent_previews_share_one_probe(cache):
    _,measurements=cache
    entered,release=threading.Event(),threading.Event()
    def probe(*args):
        entered.set();assert release.wait(2)
        return {'docker_free':1}
    measurements.side_effect=probe
    with ThreadPoolExecutor(max_workers=2) as workers:
        first=workers.submit(p.preview,'/install')
        assert entered.wait(2)
        second=workers.submit(p.preview,'/install')
        release.set()
        assert first.result(timeout=3)==second.result(timeout=3)
    assert measurements.call_count==1


def test_invalidation_during_probe_withholds_old_result(cache):
    _,measurements=cache
    def invalidate(*args):
        p.invalidate()
        return {'docker_free':1}
    measurements.side_effect=invalidate
    with pytest.raises(HTTPException,match='409'):p.preview('/install')
    measurements.side_effect=None
    p.preview('/install')
    assert measurements.call_count==2


@pytest.mark.asyncio
async def test_forecast_wording_is_request_local_and_writes_keep_real_refusal(monkeypatch):
    def failed(*args,**kwargs):
        return SimpleNamespace(returncode=2,stdout='{"ok":false,"detail":"Synthetic capacity needs more disk."}')
    monkeypatch.setattr(p.subprocess,'run',failed)
    @p.forecast
    async def preview():
        return await asyncio.to_thread(p.check,'/install')
    with pytest.raises(HTTPException) as failure:await preview()
    assert 'would be refused' in failure.value.detail and 'No update has been attempted' in failure.value.detail
    with pytest.raises(HTTPException) as failure:p.check('/install')
    assert 'was refused before it started' in failure.value.detail


def test_unavailable_identity_disables_reuse(cache,monkeypatch):
    _,measurements=cache
    p.preview('/install')
    monkeypatch.setattr(p,'_measurement_key',lambda *a:None)
    p.preview('/install');p.preview('/install')
    assert measurements.call_count==3


def test_key_tracks_actual_daemon_container_policy_and_source_metadata(tmp_path,monkeypatch):
    root=tmp_path/'install';root.mkdir()
    policy=root/'policy.py';policy.write_text('synthetic policy')
    configuration=root/'config';configuration.mkdir()
    setting=configuration/'setting';setting.write_text('first')
    info={'ID':'daemon-one','DockerRootDir':'/docker','Driver':'overlay2','ServerVersion':'20.10.24'}
    admin={'Id':'a'*64,'Image':'sha256:'+'b'*64,'State':{'StartedAt':'synthetic-start'},'Mounts':[{'Source':'/host/install','Destination':str(root)}]}
    def json_command(args):return info if args[1]=='info' else [admin]
    monkeypatch.setattr(p,'_json_command',json_command)
    monkeypatch.setattr(p,'_script',lambda:policy)
    monkeypatch.setenv('PROJECT_ROOT',str(root))
    monkeypatch.setenv('DOCKER_CONFIG',str(tmp_path/'docker-client'))
    spool=root/'.agent/updates/jobs';spool.mkdir(parents=True)
    initial=p._measurement_key('/host/install',(),())
    assert initial is not None
    assert p._measurement_key('/host/install',(),())==initial
    transient=spool/('.preflight-'+'a'*32);transient.write_text('probe');transient.unlink()
    assert p._measurement_key('/host/install',(),())==initial
    job=spool/('b'*32+'.json');job.write_text('{}')
    assert p._measurement_key('/host/install',(),())!=initial
    job.unlink()
    assert p._measurement_key('/host/install',(),())==initial
    info['ServerVersion']='23.0.0'
    assert p._measurement_key('/host/install',(),())!=initial
    info['ServerVersion']='20.10.24'
    info['ID']='another-daemon'
    assert p._measurement_key('/host/install',(),())!=initial
    info['ID']='daemon-one';admin['Id']='c'*64
    assert p._measurement_key('/host/install',(),())!=initial
    admin['Id']='a'*64;setting.write_text('changed configuration')
    assert p._measurement_key('/host/install',(),())!=initial
    assert p._measurement_key('/host/install',('local_ai_server',),())!=initial
    policy.write_text('changed policy')
    assert p._measurement_key('/host/install',(),())!=initial


def test_cache_entries_are_bounded(cache):
    _,measurements=cache
    for index in range(p.MAX_ENTRIES+5):p.preview('/install-'+str(index))
    assert len(p._cache)==p.MAX_ENTRIES
    p.preview('/install-0')
    assert measurements.call_count==p.MAX_ENTRIES+6


@pytest.mark.asyncio
async def test_real_plan_flow_reuses_only_resources_not_plan_or_active_calls(cache,monkeypatch):
    import json
    from api import system
    _,measurements=cache
    monkeypatch.setattr(system,'_project_host_root_from_admin_ui_container',lambda:'/install')
    monkeypatch.setattr(system,'_current_project_head_sha',lambda:'a'*40)
    plans=Mock(return_value=(0,json.dumps({'services_rebuild':['ai_engine'],'new_sha':'b'*40})))
    monkeypatch.setattr(system,'_run_updater_ephemeral',plans)
    observed=iter([0,1])
    async def calls():return {'reachable':True,'active_calls':next(observed)}
    monkeypatch.setattr(system,'_check_active_calls',calls)
    first=await system.updates_plan(ref='main')
    second=await system.updates_plan(ref='main')
    assert measurements.call_count==1 and plans.call_count==2
    assert first.plan['active_calls']==0 and second.plan['active_calls']==1


@pytest.fixture
def external_cache(tmp_path, monkeypatch):
    p.invalidate()
    root = tmp_path / 'install'
    root.mkdir()
    policy = tmp_path / 'policy.py'
    policy.write_text('synthetic external policy')
    info = {'ID': 'daemon', 'DockerRootDir': '/docker', 'Driver': 'overlayfs',
            'ServerVersion': '29.0.0', 'Containerd': {'Address': '/run/containerd/containerd.sock'}}
    admin = {'Id': 'a' * 64, 'Image': 'sha256:' + 'b' * 64,
             'State': {'StartedAt': 'started'},
             'Mounts': [{'Source': '/host/install', 'Destination': str(root)}]}
    reads = Mock(side_effect=lambda args: info if args[1] == 'info' else [admin])
    probe = Mock(return_value={'docker_free': 40 * 1024**3, 'project_free': 40 * 1024**3})
    monkeypatch.setattr(p, '_json_command', reads)
    monkeypatch.setattr(p, '_script', lambda: policy)
    monkeypatch.setattr(p, '_probe', probe)
    monkeypatch.setenv('PROJECT_ROOT', str(root))
    monkeypatch.setenv('DOCKER_CONFIG', str(tmp_path / 'client'))
    return info, reads, probe


def test_external_containerd_remeasures_without_extra_identity_or_full_probes(external_cache):
    _, reads, probe = external_cache
    assert p.preview('/host/install')['docker_free'] > 0
    probe.return_value = {'docker_free': 1, 'project_free': 1}
    assert p.preview('/host/install')['docker_free'] == 1
    assert probe.call_count == 2
    assert reads.call_count == 4  # Existing Docker info + Admin inspect only.
    assert not p._cache


def test_external_concurrent_previews_keep_inflight_gate_and_then_refresh(external_cache, monkeypatch):
    _, _, probe = external_cache
    entered, joined, release = threading.Event(), threading.Event(), threading.Event()
    original_future = p.Future
    class ObservedFuture(original_future):
        def result(self, *args, **kwargs):
            joined.set()
            return super().result(*args, **kwargs)
    monkeypatch.setattr(p, 'Future', ObservedFuture)
    def measure(*args):
        entered.set()
        assert release.wait(3)
        return {'docker_free': 10}
    probe.side_effect = measure
    with ThreadPoolExecutor(max_workers=2) as workers:
        first = workers.submit(p.preview, '/host/install')
        assert entered.wait(3)
        second = workers.submit(p.preview, '/host/install')
        assert joined.wait(3)
        release.set()
        assert first.result(timeout=3) == second.result(timeout=3)
    assert probe.call_count == 1
    assert not p._pending
    p.preview('/host/install')
    assert probe.call_count == 2


def test_external_invalidation_still_withholds_inflight_result(external_cache):
    _, _, probe = external_cache
    def invalidate(*args):
        p.invalidate()
        return {'docker_free': 10}
    probe.side_effect = invalidate
    with pytest.raises(HTTPException, match='409'):
        p.preview('/host/install')
    assert not p._pending and not p._cache


def test_managed_containerd_retains_successful_forecast_reuse(external_cache):
    info, _, probe = external_cache
    info['Containerd']['Address'] = '/var/run/docker/containerd/containerd.sock'
    p.preview('/host/install')
    p.preview('/host/install')
    assert probe.call_count == 1


@pytest.fixture(autouse=True)
def _legacy_update_target_transport(monkeypatch):
    """These lifecycle tests target 7.x; major preparation has separate end-to-end coverage."""
    from api import system
    from services import upgrade_prep_gate
    monkeypatch.setattr(system, '_resolve_update_ref_sha', lambda ref: 'e' * 40)
    monkeypatch.setattr(upgrade_prep_gate, 'read_tree_file', lambda *a: b'app=FastAPI(version="7.7.6")')
