"""Restore staging ownership and retry regressions; no Docker daemon required."""
import json

import pytest
from test_rc_restore import case, FakeRuntime, load, run


def volume_runtime(case, monkeypatch, failure):
    module = load()
    runtime = FakeRuntime(module, case, fail=failure)
    runtime.created = set()
    runtime.removed = []
    monkeypatch.setattr(module, '_volume_plan', lambda *a: {
        'volumes': [{'logical': 'state', 'archive': 'state.tar', 'inventory': {}}],
        'override': '', 'spans': None, 'model': {'services': {}},
    })
    runtime.create_volume = lambda name, *a: runtime.created.add(name)
    def remove(name, attempt):
        runtime.created.discard(name)
        runtime.removed.append(name)
    runtime.remove_volume = remove
    def populate(*a):
        if failure == 'populate':
            raise module.Refused('population failed')
    runtime.restore_volume = populate
    runtime.verify_volume_mapping = lambda *a: None
    if failure == 'calls':
        runtime.active_calls = lambda *a: int(bool(runtime.created))
    return module, runtime


@pytest.mark.parametrize('failure', ['calls', 'populate', 'load', 'verify'])
def test_failed_restore_removes_only_attempt_volumes_and_allows_retry(case, monkeypatch, failure):
    module, runtime = volume_runtime(case, monkeypatch, failure)
    with pytest.raises(module.RestoreFailed) as error:
        run(module, case, runtime, apply=True, confirm=lambda _: True)
    assert error.value.recovered
    assert runtime.removed and not runtime.created
    record = json.loads((__import__('pathlib').Path(error.value.directory) / 'transaction.json').read_text())
    assert record['new_volumes'] and record['phase'] == 'backed_out'
    assert all(name.startswith('ava-recovery-') for name in runtime.removed)
    runtime.fail = None
    runtime.restore_volume = lambda *a: None
    runtime.active_calls = lambda *a: 0
    result = run(module, case, runtime, apply=True, confirm=lambda _: True)
    assert result['state'] == 'restored'
    assert set(result['volume_mapping'].values()) == runtime.created
    assert runtime.created.isdisjoint(runtime.removed)


def test_cleanup_failure_stays_pending_and_retry_removes_only_owned_volume(case, monkeypatch):
    module, runtime = volume_runtime(case, monkeypatch, 'calls')
    remove = runtime.remove_volume
    runtime.remove_volume = lambda *a: (_ for _ in ()).throw(module.Refused('volume in use'))
    with pytest.raises(module.RestoreFailed) as error:
        run(module, case, runtime, apply=True, confirm=lambda _: True)
    assert not error.value.recovered and runtime.created
    pending = module._pending_restore(case[0])
    assert pending and pending[1]['new_volumes'] == sorted(runtime.created)
    runtime.remove_volume = remove
    runtime.active_calls = lambda *a: 0
    result = run(module, case, runtime, apply=True, confirm=lambda _: True)
    assert result['state'] == 'backed_out' and not runtime.created
    assert module._pending_restore(case[0]) is None


@pytest.mark.parametrize('labels,used', [({'ava.recovery': 'other'}, False), ({'ava.recovery': 'attempt'}, True)])
def test_native_cleanup_preserves_foreign_or_referenced_volume(labels, used):
    module = load()
    runtime = object.__new__(module.Runtime)
    events = []
    def docker(*args):
        events.append(args)
        if args[:2] == ('volume', 'ls'):
            return b'ava-recovery-attempt-state\n'
        if args[:2] == ('volume', 'inspect'):
            return json.dumps([{'Name': 'ava-recovery-attempt-state', 'Labels': labels}]).encode()
        if args[:2] == ('volume', 'rm'):
            assert '--force' not in args
            if used:
                raise module.Refused('in use')
        return b''
    runtime.docker = docker
    with pytest.raises(module.Refused):
        runtime.remove_volume('ava-recovery-attempt-state', 'attempt')
    if labels['ava.recovery'] != 'attempt':
        assert not any(args[:2] == ('volume', 'rm') for args in events)


def test_native_cleanup_missing_volume_is_idempotent():
    module = load()
    runtime = object.__new__(module.Runtime)
    runtime.docker = lambda *args: b''
    runtime.remove_volume('ava-recovery-attempt-state', 'attempt')


def test_stop_refuses_changed_running_set_before_stopping(case):
    module = load()
    runtime = object.__new__(module.Runtime)
    runtime.manifest = case[2]
    previous = {'installation': case[2]['installation'], 'prior_running': [], 'services': []}
    runtime.snapshot = lambda *args: dict(previous, prior_running=['ai_engine'], services=[{'name': 'ai_engine', 'running': True}])
    runtime.active_calls = lambda *args: 0
    runtime.docker = lambda *args: pytest.fail('must refuse before stopping a changed service set')
    with pytest.raises(module.Refused, match='changed'):
        runtime.stop(previous)


@pytest.mark.parametrize('mount', [
    {'Type': 'bind', 'Source': '/synthetic/install/data', 'RW': True},
    {'Type': 'volume', 'Name': 'original-state', 'RW': True},
])
def test_restore_writer_gate_refuses_unowned_running_sidecar(mount):
    module = load()
    runtime = object.__new__(module.Runtime)
    runtime.docker = lambda *args: b'sidecar'
    runtime.docker_json = lambda *args: [{
        'Id': 'sidecar', 'State': {'Running': True}, 'Mounts': [mount],
    }]
    with pytest.raises(module.common.Refused, match='Another container'):
        runtime.check_other_writers({
            'installation': {'path': '/synthetic/install', 'project': 'synthetic'},
            'services': [{'container_id': 'owned'}], 'volumes': ['original-state'],
        })


def test_cleanup_rejects_journal_name_outside_attempt(tmp_path):
    module = load()
    runtime = type('Runtime', (), {'remove_volume': lambda *args: pytest.fail('foreign volume removal')})()
    with pytest.raises(module.Refused, match='ownership'):
        module._cleanup_volumes(runtime, tmp_path / '.ava-restore-attempt', {'new_volumes': ['original-state']})


def test_volume_creation_is_journaled_before_docker_response(case, monkeypatch):
    from pathlib import Path
    module, runtime = volume_runtime(case, monkeypatch, None)
    create = runtime.create_volume
    def interrupted(name, *args):
        journal = next(case[0].parent.glob('.ava-restore-*/transaction.json'))
        assert name in json.loads(journal.read_text())['new_volumes']
        create(name, *args)
        raise KeyboardInterrupt()
    runtime.create_volume = interrupted
    with pytest.raises(module.RestoreFailed) as error:
        run(module, case, runtime, apply=True, confirm=lambda _: True)
    assert error.value.recovered
    assert runtime.removed and not runtime.created
    assert json.loads((Path(error.value.directory) / 'transaction.json').read_text())['phase'] == 'backed_out'


def test_restore_preflight_reserves_actual_tmpdir_before_mutation(case, monkeypatch, tmp_path):
    from pathlib import Path
    from types import SimpleNamespace
    import stat
    module = load()
    temporary = tmp_path / 'workspace'
    temporary.mkdir()
    real_stat = module.os.stat
    def observed(path, *args, **kwargs):
        if Path(path) == temporary:
            return SimpleNamespace(st_dev=-99, st_mode=stat.S_IFDIR)
        return real_stat(path, *args, **kwargs)
    monkeypatch.setattr(module.tempfile, 'gettempdir', lambda: str(temporary))
    monkeypatch.setattr(module.os, 'stat', observed)
    monkeypatch.setattr(module.os, 'statvfs', lambda path: SimpleNamespace(
        f_bavail=0 if Path(path) == temporary else 100 * 1024**3, f_frsize=1))
    runtime = module.Runtime(case[2])
    with pytest.raises(module.Refused, match='workspace'):
        runtime.preflight(case[0], case[1], case[2], {'info': {'DockerRootDir': str(tmp_path)}})


@pytest.mark.parametrize('active,foreign', [(False, False), (True, False), (False, True)])
def test_cleanup_saved_only_container_references_without_forcing(case, active, foreign):
    module = load()
    runtime = module.Runtime(case[2])
    volume = 'ava-recovery-attempt-state'
    binding = case[2]['installation']
    references = {'a' * 64}
    events = []
    def docker(*args):
        events.append(args)
        if args[:2] == ('volume', 'ls'):
            return volume.encode()
        if args[:2] == ('volume', 'inspect'):
            return json.dumps([{'Name': volume, 'Labels': {'ava.recovery': 'attempt'}}]).encode()
        if args[:2] == ('ps', '-aq'):
            assert '--no-trunc' in args
            return '\n'.join(references).encode()
        if args[0] == 'inspect':
            return json.dumps([{
                'Id': 'a' * 64, 'Image': case[3], 'State': {'Running': active},
                'Config': {'Labels': {
                    'com.docker.compose.service': 'ai_engine',
                    'com.docker.compose.project': 'foreign' if foreign else binding['project'],
                    'com.docker.compose.project.working_dir': binding['path'],
                }},
                'Mounts': [{'Type': 'volume', 'Name': volume}],
            }]).encode()
        if args[0] == 'rm':
            assert args == ('rm', 'a' * 64)
            references.remove(args[1])
            return b''
        if args[:2] == ('volume', 'rm'):
            assert not references and args == ('volume', 'rm', volume)
            return b''
        pytest.fail(repr(args))
    runtime.docker = docker
    if active or foreign:
        with pytest.raises(module.Refused, match='active or unverified'):
            runtime.remove_volume(volume, 'attempt')
        assert not any(args[0] == 'rm' or args[:2] == ('volume', 'rm') for args in events)
    else:
        runtime.remove_volume(volume, 'attempt')
        assert not references and events[-1] == ('volume', 'rm', volume)


def test_restore_active_calls_preserves_configured_unavailable_endpoint(case):
    module = load()
    runtime = module.Runtime(case[2])
    endpoint = 'http://127.0.0.1:15001/sessions/stats'
    runtime.docker = lambda *args: json.dumps({'unavailable_endpoint': endpoint}).encode()
    state = {'services': [{'name': 'ai_engine', 'running': True, 'container_id': 'owned'}]}
    with pytest.raises(module.Refused) as error:
        runtime.active_calls(state)
    assert endpoint in str(error.value)
    assert 'nothing may be stopped' in str(error.value)


def test_restore_active_calls_classifies_docker_refusal_without_child_output(case):
    module = load()
    runtime = module.Runtime(case[2])
    def docker(*args):
        raise module.Refused('SYNTHETIC_SECRET child command error')
    runtime.docker = docker
    state = {'services': [{'name': 'ai_engine', 'running': True, 'container_id': 'owned'}]}
    with pytest.raises(module.Refused) as error:
        runtime.active_calls(state)
    detail = str(error.value)
    assert 'SYNTHETIC_SECRET' not in detail
    assert 'HEALTH_BIND_HOST/HEALTH_BIND_PORT' in detail
    assert 'health.host/health.port' in detail
    assert 'no service may be stopped' in detail


def test_restore_active_calls_accepts_known_zero_counts(case):
    module = load()
    runtime = module.Runtime(case[2])
    runtime.docker = lambda *args: json.dumps(dict(active_calls=0, active_playbacks=0, provider_sessions=0)).encode()
    state = {'services': [{'name': 'ai_engine', 'running': True, 'container_id': 'owned'}]}
    assert runtime.active_calls(state) == 0
