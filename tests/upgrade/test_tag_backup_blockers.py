"""Recovery endpoint and workspace regressions; no Docker or PBX required."""
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest
from scripts.upgrade_recovery import common


@pytest.mark.parametrize('yaml_host,yaml_port,environment,expected', [
    ('127.0.0.1', 15000, {}, '127.0.0.1:15000'),
    ('127.0.0.2', 15001, {}, '127.0.0.2:15001'),
    ('127.0.0.2', 15001, {'HEALTH_BIND_HOST':'127.0.0.3','HEALTH_BIND_PORT':'15002'}, '127.0.0.3:15002'),
    ('0.0.0.0', 15001, {}, '127.0.0.1:15001'),
    ('127.0.0.2', 15001, {'HEALTH_BIND_PORT':''}, '127.0.0.1:15000'),
    ('::', 15001, {}, '[::1]:15001'),
])
def test_probe_uses_engine_config_and_environment(tmp_path, yaml_host, yaml_port, environment, expected):
    # Execute the actual shipped container probe with only config/network substituted.
    calls = []
    def docker(*args):
        code = args[-1]
        setup = """import sys, types, urllib.request, os
for name in ('HEALTH_BIND_HOST','HEALTH_BIND_PORT'): os.environ.pop(name, None)
os.environ.update(__ENVIRONMENT__)
module = types.ModuleType('src.config')
module.load_config = lambda: types.SimpleNamespace(health=types.SimpleNamespace(host=__HOST__,port=__PORT__))
sys.modules['src.config'] = module
class Response:
    status = 200
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def read(self, size): return b'{"active_calls":0,"active_playbacks":0,"provider_sessions":0}'
class Opener:
    def open(self, url, timeout):
        assert url == __EXPECTED__
        return Response()
urllib.request.build_opener = lambda *args: Opener()
""".replace('__ENVIRONMENT__', repr(environment)).replace('__HOST__', repr(yaml_host)).replace('__PORT__', repr(yaml_port)).replace('__EXPECTED__', repr('http://' + expected + '/sessions/stats'))
        result = subprocess.run([sys.executable, '-c', setup + '\n' + code], capture_output=True, check=True)
        calls.append(args)
        return result.stdout
    assert common.engine_idle_counts(docker, [{'name':'ai_engine','container_id':'engine','running':True}])['active_calls'] == 0
    assert len(calls) == 1


def test_probe_refusal_names_only_safe_endpoint():
    services = [{'name':'ai_engine','container_id':'engine','running':True}]
    with pytest.raises(common.Refused, match='127.0.0.2:15001'):
        common.engine_idle_counts(lambda *a: b'{"unavailable_endpoint":"http://127.0.0.2:15001/sessions/stats"}', services)
    with pytest.raises(common.Refused) as error:
        common.engine_idle_counts(lambda *a: b'{"unavailable_endpoint":"http://token:secret@host/sessions/stats"}', services)
    assert 'secret' not in str(error.value)


def test_stopped_engine_needs_no_probe():
    assert common.engine_idle_counts(lambda *a: pytest.fail('exec on stopped engine'), [{'name':'ai_engine','running':False}])['active_calls'] == 0


@pytest.mark.parametrize('same_device', [False, True])
def test_space_charged_to_actual_filesystem(monkeypatch, tmp_path, same_device):
    destination = tmp_path / 'backup'; destination.mkdir()
    temporary = tmp_path / 'tmp'; temporary.mkdir()
    monkeypatch.setattr(common.tempfile, 'gettempdir', lambda: str(temporary))
    original_stat = Path.stat
    def stat(path, *a, **kw):
        if path == destination: return SimpleNamespace(st_dev=1)
        if path == temporary: return SimpleNamespace(st_dev=1 if same_device else 2)
        return original_stat(path, *a, **kw)
    monkeypatch.setattr(Path, 'stat', stat)
    checked = []
    def usage(path):
        checked.append(path)
        return SimpleNamespace(free=100 if path == str(destination) else 19)
    monkeypatch.setattr(common.shutil, 'disk_usage', usage)
    if same_device:
        common.check_workspace_space(destination, 70, 20)
        assert checked == [str(destination)]
        with pytest.raises(common.Refused, match=str(destination)):
            common.check_workspace_space(destination, 90, 20)
    else:
        with pytest.raises(common.Refused, match=str(temporary)):
            common.check_workspace_space(destination, 70, 20)
        assert checked == [str(destination), str(temporary)]


def test_sqlite_temp_capacity_is_database_only_and_checked_before_writes(tmp_path, monkeypatch):
    import sqlite3
    root = tmp_path / 'install'; root.mkdir()
    (root / 'model.bin').write_bytes(b'x' * 100000)
    db = root / 'calls.db'
    with sqlite3.connect(str(db)) as connection:
        connection.execute('create table call_records (id int)')
    entries = [{'path': p.name, 'type':'file', 'size':p.stat().st_size} for p in root.iterdir()]
    assert common.sqlite_workspace_bytes(root, entries) == db.stat().st_size
    def no_space(*args):
        raise common.Refused('synthetic temporary filesystem short')
    monkeypatch.setattr(common, 'check_workspace_space', no_space)
    monkeypatch.setattr(common.tempfile, 'TemporaryDirectory', lambda **kw: pytest.fail('created before capacity gate'))
    with pytest.raises(common.Refused, match='temporary filesystem'):
        common.check_sqlite(root)


def test_volume_verification_checks_temp_before_extract(tmp_path, monkeypatch):
    import tarfile
    from scripts.upgrade_recovery import volumes
    archive = tmp_path / 'volume.tar'
    with tarfile.open(str(archive), 'w'):
        pass
    def no_space(*args):
        raise common.Refused('synthetic volume temporary filesystem short')
    monkeypatch.setattr(common, 'check_workspace_space', no_space)
    monkeypatch.setattr(volumes.tempfile, 'TemporaryDirectory', lambda **kw: pytest.fail('extracted before capacity gate'))
    with pytest.raises(common.Refused, match='temporary filesystem'):
        volumes.archive_sqlite(archive)


def test_failed_docker_probe_gives_safe_endpoint_guidance():
    def docker(*args):
        raise common.Refused('private synthetic secret should never surface')
    with pytest.raises(common.Refused) as error:
        common.engine_idle_counts(docker, [{'name':'ai_engine','running':True,'container_id':'test'}])
    assert 'health.host/health.port' in str(error.value)
    assert 'secret' not in str(error.value)


def test_workspace_honors_tmpdir(monkeypatch, tmp_path):
    monkeypatch.setenv('TMPDIR', str(tmp_path))
    monkeypatch.setattr(common.tempfile, 'tempdir', None)
    seen = []
    monkeypatch.setattr(common.shutil, 'disk_usage', lambda path: seen.append(path) or SimpleNamespace(free=1000))
    common.check_workspace_space(tmp_path, 10, 20)
    assert common.tempfile.gettempdir() == str(tmp_path)
    assert seen == [str(tmp_path)]


def test_observed_backup_plan_charges_data_once_and_temp_largest_peak(tmp_path, monkeypatch):
    from tests.upgrade.test_rc_backup import NativeFixture, installation
    from scripts.upgrade_recovery import backup

    class VolumeFixture(NativeFixture):
        sizes = {'synthetic_models': 30 * 1024**3, 'synthetic_state': 20 * 1024**3}

        def __init__(self, install):
            super().__init__(install)
            self.config['volumes'] = {'models': {}, 'state': {}}
            self.containers[0]['Mounts'] = [
                {'Type':'volume', 'Name':'synthetic_' + logical, 'Destination':'/synthetic/' + logical}
                for logical in ('models', 'state')
            ]

        def volume_usage(self, names):
            assert names == set(self.sizes)
            return dict(self.sizes)

        def docker_json(self, *args):
            if args[:2] == ('volume', 'inspect'):
                return [{'Driver':'local', 'Options':{}, 'Labels':{
                    'com.docker.compose.project':'asterisk-ai-voice-agent',
                    'com.docker.compose.volume':args[2][len('synthetic_'):],
                }}]
            return super().docker_json(*args)

    install = installation(tmp_path)
    monkeypatch.setattr(backup, 'check_host_storage', lambda path: None)
    runtime = VolumeFixture(install)
    plan = runtime.observe(install)
    source = sum(entry.get('size', 0) for entry in common.tree_inventory(install))
    breakdown = plan['storage_requirements']
    assert breakdown['source_copy_bytes'] == source
    assert breakdown['volume_archive_data_bytes'] == 50 * 1024**3
    assert plan['required_bytes'] == sum(breakdown.values())
    assert plan['temporary_bytes'] == 60 * 1024**3 + 256 * 1024**2
    # Increase the same source tree and volume set: no extra copy multipliers
    # may be hidden in the actual production observer's total.
    (install / 'model.bin').write_bytes(b'x' * 10000)
    runtime.sizes = {'synthetic_models':31 * 1024**3, 'synthetic_state':21 * 1024**3}
    grown = runtime.observe(install)
    assert grown['required_bytes'] - plan['required_bytes'] == 2 * 1024**3 + 10000 + 4096
    assert grown['temporary_bytes'] - plan['temporary_bytes'] == 2 * 1024**3
    preview = backup.preview(plan, tmp_path / 'backup')
    assert preview['storage_requirements'] == breakdown
    assert '100,000 entries per volume' in preview['volume_metadata_reserve_notice']
    assert preview['temporary_required_bytes'] == plan['temporary_bytes']
