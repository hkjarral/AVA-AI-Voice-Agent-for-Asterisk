"""Bounded receipt reads use synthetic local files, never private archives."""
import importlib.util
import json
import os
from pathlib import Path
import stat
from datetime import datetime, timezone, timedelta
import pytest
from test_rc_backup_receipt import sample_receipt
ROOT = Path(__file__).resolve().parents[2]

def module():
    spec = importlib.util.spec_from_file_location('canonical_receipt', ROOT / 'cli/internal/prepare8/receipt.py')
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value

@pytest.fixture
def fixture(tmp_path):
    root = tmp_path / 'install'
    records = root / 'data/upgrade-prep/backup-receipts'
    records.mkdir(parents=True)
    for p in (root, root / 'data', records.parent, records):
        p.chmod(493)
    value = sample_receipt(root)
    stamp = datetime.now(timezone.utc) - timedelta(minutes=1)
    for key in ('completed_at', 'verified_at', 'resumed_at'):
        value[key] = stamp.isoformat()
    value['issuer']['profile'] = 'operator_trusted_same_uid' if os.geteuid() == 1000 else 'qualified_distinct_uid'
    path = records / (value['backup_id'] + '.json')
    path.write_text(json.dumps(value))
    path.chmod(420)
    expected = {k: value[k] for k in ('install_path', 'source_commit', 'tool', 'selection', 'configuration')}
    mapping = {'uid_map': '0 0 4294967295\n', 'gid_map': '0 0 4294967295\n', 'reader_uid': 1000, 'reader_gid': 1000, 'device': root.stat().st_dev}
    return (root, records, path, value, expected, mapping)

def read(fixture):
    root, _, _, _, expected, mapping = fixture
    return module().read_receipts(root, expected, mapping, now=datetime.now(timezone.utc))

def test_verified_file_is_bounded_and_returns_private_identity(fixture):
    result = read(fixture)
    assert result['state'] == 'verified'
    assert result['receipt']['receipt_id'] == 'a' * 32
    assert len(result['receipt']['file_identity']) == 8
    assert result['receipt']['provenance'] in ('distinct_uid', 'operator_trusted')
    assert not (fixture[0].parent / 'private-copy').exists()

@pytest.mark.parametrize('change', ['partial', 'large', 'symlink', 'hardlink', 'mode', 'directory', 'duplicate', 'unknown', 'future', 'stale', 'source', 'selection', 'configuration', 'tool', 'mapping', 'device'])
def test_invalid_record_never_passes(fixture, change):
    root, records, path, value, expected, mapping = fixture
    if change == 'partial':
        path.chmod(384)
    elif change == 'large':
        path.write_bytes(b' ' * 16385)
    elif change == 'symlink':
        outside = root.parent / 'outside'
        path.rename(outside)
        path.symlink_to(outside)
    elif change == 'hardlink':
        os.link(path, root.parent / 'linked')
    elif change == 'mode':
        path.chmod(436)
    elif change == 'directory':
        records.chmod(509)
    elif change == 'duplicate':
        path.write_text('{"schema_version":1,' + path.read_text()[1:])
    elif change == 'unknown':
        value['unexpected'] = 'private'
        path.write_text(json.dumps(value))
    elif change in ('future', 'stale'):
        for key in ('completed_at', 'verified_at', 'resumed_at'):
            value[key] = (datetime.now(timezone.utc) + timedelta(days=1 if change == 'future' else -2)).isoformat()
        path.write_text(json.dumps(value))
    elif change == 'source':
        expected['source_commit'] = 'f' * 40
    elif change in ('selection', 'configuration', 'tool'):
        expected[change] = {}
    elif change == 'mapping':
        mapping['uid_map'] = 'unsupported'
    elif change == 'device':
        mapping['device'] += 1
    assert read(fixture)['state'] == 'not_verified'
    assert 'private' not in json.dumps(read(fixture))

def test_exact_64_entry_bound_is_unknown_without_mutation(fixture):
    root, records, path, *_ = fixture
    for i in range(63):
        (records / ('old' + str(i))).write_bytes(b'')
    before = sorted((p.name for p in records.iterdir()))
    result = read(fixture)
    assert result['reason'] == 'too_many_records'
    assert before == sorted((p.name for p in records.iterdir()))

def test_missing_record_distinct_from_invalid(fixture):
    fixture[2].unlink()
    assert read(fixture)['reason'] == 'not_found'

def test_immutable_projection_matches_producer_bytes():
    assert (ROOT / 'cli/internal/prepare8/receipt_binding.py').read_bytes() == (ROOT / 'scripts/upgrade_recovery/backup_receipt.py').read_bytes()

def test_reader_rejects_record_replacement_during_bounded_read(fixture, monkeypatch):
    reader = module()
    root, records, path, *_ = fixture
    original = reader.os.read
    replaced = []

    def replace(fd, count):
        raw = original(fd, count)
        if not replaced:
            original_path = records / 'old'
            path.rename(original_path)
            path.write_bytes(original_path.read_bytes())
            path.chmod(420)
            replaced.append(True)
        return raw
    monkeypatch.setattr(reader.os, 'read', replace)
    assert reader.read_receipts(root, fixture[4], fixture[5], now=datetime.now(timezone.utc))['state'] == 'not_verified'

def test_63_records_is_allowed_and_orphans_are_ignored(fixture):
    root, records, path, *_ = fixture
    for i in range(62):
        (records / ('old' + str(i))).write_bytes(b'')
    assert read(fixture)['state'] == 'verified'

def test_current_config_binding_excludes_history_and_uses_absent_witnesses():
    reader = module()
    selection = {'ordered_compose_files': ['docker-compose.yml'], 'ordered_environment_files': []}
    inventory = [{'path': 'config/ai-agent.yaml', 'type': 'file', 'sha256': 'b' * 64}]
    first = reader.binding.configuration_binding(inventory, selection)
    assert first == reader.binding.configuration_binding(inventory + [{'path': 'data/history.db', 'type': 'file', 'sha256': 'c' * 64}], selection)
    assert first != reader.binding.configuration_binding(inventory + [{'path': '.env', 'type': 'file', 'sha256': 'c' * 64}], selection)


def test_same_instant_with_different_timestamp_spelling_is_ambiguous(fixture):
    root, records, path, value, expected, mapping = fixture
    from copy import deepcopy
    second = deepcopy(value)
    second['backup_id'] = 'b' * 32
    second['completed_at'] = value['completed_at'].replace('+00:00', 'Z')
    other = records / (second['backup_id'] + '.json')
    other.write_text(json.dumps(second))
    other.chmod(0o644)
    assert read(fixture)['reason'] == 'ambiguous'


def test_invalid_old_record_does_not_hide_independently_valid_current_record(fixture):
    root, records, path, value, expected, mapping = fixture
    other = records / ('b' * 32 + '.json')
    other.write_bytes(b'malformed')
    other.chmod(0o644)
    assert read(fixture)['state'] == 'verified'


def test_host_visibility_uses_host_file_ids_and_qualified_admin_map(fixture):
    fixture[5]['visibility'] = 'host'
    assert read(fixture)['state'] == 'verified'


def test_build_identity_binds_exact_nine_module_bytes(tmp_path):
    spec = importlib.util.spec_from_file_location('build_identity', ROOT / 'scripts/build_prepare8_identity.py')
    generator = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(generator)
    value = generator.build(ROOT, '7.7.6', 'f' * 40)
    assert value['release'] == 'v7.7.6'
    assert set(value['modules_sha256']) == set(module().binding.TOOL_FILES)
    for name in value['modules_sha256']:
        import hashlib
        assert value['modules_sha256'][name] == hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
    with pytest.raises(ValueError):
        generator.build(ROOT, 'unqualified', 'f' * 40)
    with pytest.raises(ValueError):
        generator.build(ROOT, '7.7.6', 'unknown')
