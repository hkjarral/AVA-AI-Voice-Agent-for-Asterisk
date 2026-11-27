"""Real isolated account metadata shares the configuration source generation."""
import json
import os

import pytest

from tests.test_upgrade_prep_collection import project, STAMP


def users_source(root, **changes):
    import auth
    source = root / 'config/users.json'
    entry = {'username': 'synthetic-private-user',
             'hashed_password': auth.get_password_hash('synthetic-private-password'),
             'disabled': False, 'must_change_password': False, **changes}
    source.write_text(json.dumps({'synthetic-private-user': entry}))
    source.chmod(0o600)
    return source


@pytest.mark.asyncio
async def test_owned_common_generation_observes_legacy_accounts_without_values_or_writes(tmp_path):
    from services import upgrade_prep
    database = project(tmp_path)
    source = users_source(tmp_path)
    metadata = source.stat()
    before = {str(p.relative_to(tmp_path)): p.read_bytes()
              for p in tmp_path.rglob('*') if p.is_file()}
    result = await upgrade_prep.read_preparation_observations(
        tmp_path, database, source, checked_at=STAMP)
    assert set(result) == {'accounts', 'config_agents'}
    assert result['accounts']['reason'] == 'accounts_readable'
    assert result['accounts']['counts'] == {
        'accounts': 1, 'disabled_accounts': 0, 'password_change_required': 0}
    assert result['config_agents']['reason'] == 'config_agents_compatible'
    assert 'synthetic-private' not in json.dumps(result)
    assert '$pbkdf2' not in json.dumps(result) and str(tmp_path) not in json.dumps(result)
    assert before == {str(p.relative_to(tmp_path)): p.read_bytes()
                      for p in tmp_path.rglob('*') if p.is_file()}
    after = source.stat()
    fields = ('st_dev', 'st_ino', 'st_mode', 'st_uid', 'st_gid', 'st_size', 'st_mtime_ns', 'st_ctime_ns')
    assert tuple(getattr(metadata, field) for field in fields) == tuple(getattr(after, field) for field in fields)


@pytest.mark.asyncio
async def test_malformed_account_metadata_does_not_blank_qualified_configuration(tmp_path):
    from services import upgrade_prep
    database = project(tmp_path)
    source = users_source(tmp_path)
    source.write_text('synthetic-private-invalid-json')
    result = await upgrade_prep.read_preparation_observations(
        tmp_path, database, source, checked_at=STAMP)
    assert result['accounts']['reason'] == 'accounts_unavailable'
    assert result['config_agents']['reason'] == 'config_agents_compatible'


@pytest.mark.asyncio
async def test_unavailable_configuration_does_not_blank_qualified_account_metadata(tmp_path):
    from services import upgrade_prep
    database = project(tmp_path)
    source = users_source(tmp_path)
    (tmp_path / 'config/ai-agent.yaml').write_text('providers: [')
    result = await upgrade_prep.read_preparation_observations(
        tmp_path, database, source, checked_at=STAMP)
    assert result['accounts']['reason'] == 'accounts_readable'
    assert result['config_agents']['state'] != 'pass'


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['replace', 'same_size_change', 'missing_arrival'])
async def test_actual_account_source_generation_is_bracketed_across_fact_exchange(tmp_path, monkeypatch, kind):
    from services import upgrade_prep
    database = project(tmp_path)
    source = users_source(tmp_path)
    replacement = tmp_path / 'replacement.json'
    replacement.write_bytes(source.read_bytes())
    if kind == 'missing_arrival':
        source.unlink()
    sample = upgrade_prep._sample_environment

    def change(names):
        if kind == 'replace':
            replacement.replace(source)
        elif kind == 'missing_arrival':
            source.write_bytes(replacement.read_bytes())
        else:
            before = source.read_bytes()
            after = before.replace(b'"disabled": false', b'"disabled": true ')
            assert len(before) == len(after) and before != after
            source.write_bytes(after)
        return sample(names)

    monkeypatch.setattr(upgrade_prep, '_sample_environment', change)
    result = await upgrade_prep.read_preparation_observations(tmp_path, database, source, checked_at=STAMP)
    assert all(item['reason'] == 'input_changed' and item['checked_at'] is None for item in result.values())


@pytest.mark.asyncio
@pytest.mark.parametrize('kind,reason', [
    ('outside', 'accounts_unavailable'), ('alternate', 'accounts_unavailable'),
    ('relative', 'accounts_unavailable'), ('missing', 'accounts_unavailable'),
    ('symlink', 'accounts_unavailable'), ('fifo', 'accounts_unavailable'),
    ('oversized', 'input_too_large'), ('rows', 'input_too_large'),
    ('unsupported_hash', 'accounts_need_review'), ('disabled', 'accounts_need_review'),
    ('must_change', 'accounts_need_review'), ('deep_json', 'accounts_unavailable'),
])
async def test_account_source_binding_bounds_and_legacy_metadata_stay_conservative(tmp_path, kind, reason):
    from services import upgrade_prep
    database = project(tmp_path)
    source = users_source(tmp_path)
    configured = source
    if kind == 'outside':
        configured = tmp_path.parent / 'unqualified-source.json'
    elif kind == 'alternate':
        configured = tmp_path / 'config/other-users.json'
    elif kind == 'relative':
        configured = 'config/users.json'
    elif kind == 'missing':
        source.unlink()
    elif kind in ('symlink', 'fifo'):
        source.unlink()
        if kind == 'symlink':
            source.symlink_to(tmp_path / 'unqualified-target')
        else:
            os.mkfifo(source)
    elif kind == 'oversized':
        source.write_bytes(b' ' * (256 * 1024 + 1))
    elif kind == 'rows':
        source.write_text(json.dumps({'x' + str(i): {} for i in range(10001)}))
    elif kind == 'deep_json':
        source.write_text('[' * 1100 + '0' + ']' * 1100)
    else:
        users_source(tmp_path, **{'unsupported_hash': {'hashed_password': 'synthetic-private-unsupported'},
                                 'disabled': {'disabled': True},
                                 'must_change': {'must_change_password': True}}[kind])
    result = await upgrade_prep.read_preparation_observations(tmp_path, database, configured, checked_at=STAMP)
    assert result['accounts']['reason'] == reason
    assert result['config_agents']['reason'] == 'config_agents_compatible'
    assert 'synthetic-private' not in json.dumps(result) and str(tmp_path) not in json.dumps(result)


@pytest.mark.asyncio
async def test_actual_common_child_never_imports_application_or_store_writers(tmp_path, monkeypatch):
    import asyncio
    from services import upgrade_prep
    database = project(tmp_path)
    source = users_source(tmp_path)
    before = source.read_bytes()
    spawn = asyncio.create_subprocess_exec
    children = []
    guard = '''import builtins
original_import = builtins.__import__
def guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
    blocked = ('auth', 'main', 'agents_store', 'services.accounts', 'services.account_conversion')
    if level == 0 and (name in blocked or name == 'services' and
                       any(part in ('accounts', 'account_conversion') for part in (fromlist or ()))):
        raise AssertionError('writer import: ' + name)
    return original_import(name, globals, locals, fromlist, level)
builtins.__import__ = guarded_import
'''

    async def tracked(*argv, **kwargs):
        arguments = list(argv)
        arguments[4] = guard + arguments[4]
        kwargs['stderr'] = asyncio.subprocess.PIPE
        child = await spawn(*arguments, **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(upgrade_prep.asyncio, 'create_subprocess_exec', tracked)
    result = await upgrade_prep.read_preparation_observations(tmp_path, database, source, checked_at=STAMP)
    assert await children[0].stderr.read() == b''
    assert result['accounts']['reason'] == 'accounts_readable'
    assert result['config_agents']['reason'] == 'config_agents_compatible'
    assert len(children) == 1 and children[0].returncode == 0
    assert source.read_bytes() == before


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['extra_observation', 'extra_account_field', 'boolean_count', 'unknown_reason', 'oversized_padding'])
async def test_aggregate_protocol_refuses_unqualified_child_fields_and_reaps(tmp_path, monkeypatch, kind):
    import asyncio
    from services import upgrade_prep
    database = project(tmp_path)
    source = users_source(tmp_path)
    accounts = {'state': 'pass', 'reason': 'accounts_readable', 'checked_at': STAMP,
                'counts': {'accounts': 1, 'disabled_accounts': 0, 'password_change_required': 0}}
    observations = {'accounts': accounts, 'config_agents': {'state': 'not_observed',
                    'reason': 'config_inputs_unavailable', 'checked_at': STAMP}}
    if kind == 'extra_observation':
        observations['credential'] = 'synthetic-private-secret'
    elif kind == 'extra_account_field':
        accounts['password'] = 'synthetic-private-secret'
    elif kind == 'boolean_count':
        accounts['counts']['accounts'] = True
    elif kind == 'unknown_reason':
        accounts['reason'] = 'synthetic-private-reason'
    payload = json.dumps({'schema_version': 2, 'kind': 'observations', 'observations': observations})
    if kind == 'oversized_padding':
        payload += ' ' * 16384
    code = 'import time;print(' + repr(payload) + ',flush=True)' + (
        '' if kind == 'oversized_padding' else ';time.sleep(10)')
    spawn = asyncio.create_subprocess_exec
    children = []

    async def unqualified(*argv, **kwargs):
        arguments = list(argv)
        arguments[4] = code
        child = await spawn(*arguments, **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(upgrade_prep.asyncio, 'create_subprocess_exec', unqualified)
    result = await upgrade_prep.read_preparation_observations(tmp_path, database, source, checked_at=STAMP)
    assert result['accounts']['reason'] == 'accounts_unavailable'
    assert result['config_agents']['reason'] == 'config_inputs_unavailable'
    assert 'synthetic-private' not in json.dumps(result)
    assert len(children) == 1 and children[0].returncode is not None


@pytest.mark.asyncio
async def test_invalid_configured_source_cannot_spawn_or_guess_a_default(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock
    from services import upgrade_prep
    database = project(tmp_path)
    users_source(tmp_path)
    spawn = AsyncMock(side_effect=AssertionError('must not spawn'))
    monkeypatch.setattr(upgrade_prep.asyncio, 'create_subprocess_exec', spawn)
    result = await upgrade_prep.read_preparation_observations(tmp_path, database, None, checked_at=STAMP)
    assert result['accounts']['reason'] == 'accounts_unavailable'
    spawn.assert_not_called()


@pytest.mark.asyncio
async def test_aggregate_entrypoint_retains_shared_admission_until_cancelled_child_is_reaped(tmp_path, monkeypatch):
    import asyncio
    from services import upgrade_prep
    database = project(tmp_path)
    source = users_source(tmp_path)
    original = source.read_bytes()
    spawn = asyncio.create_subprocess_exec
    started, reaping, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    children = []

    async def held_child(*argv, **kwargs):
        arguments = list(argv)
        arguments[4] = 'import time;time.sleep(10)'
        child = await spawn(*arguments, **kwargs)
        children.append(child)
        wait = child.wait

        async def held_wait():
            reaping.set()
            await release.wait()
            return await wait()

        child.wait = held_wait
        started.set()
        return child

    monkeypatch.setattr(upgrade_prep.asyncio, 'create_subprocess_exec', held_child)
    task = asyncio.create_task(upgrade_prep.read_preparation_observations(tmp_path, database, source, checked_at=STAMP))
    try:
        await asyncio.wait_for(started.wait(), 1)
        task.cancel()
        await asyncio.wait_for(reaping.wait(), 1)
        assert not task.done()
        busy = await upgrade_prep.read_preparation_observations(tmp_path, database, source, checked_at=STAMP)
        assert busy['accounts']['reason'] == 'accounts_unavailable' and len(children) == 1
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert children[0].returncode is not None and source.read_bytes() == original
        monkeypatch.setattr(upgrade_prep.asyncio, 'create_subprocess_exec', spawn)
        assert (await upgrade_prep.read_preparation_observations(tmp_path, database, source,
                checked_at=STAMP))['accounts']['reason'] == 'accounts_readable'
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        for child in children:
            if child.returncode is None:
                child.kill()
                await child.wait()
