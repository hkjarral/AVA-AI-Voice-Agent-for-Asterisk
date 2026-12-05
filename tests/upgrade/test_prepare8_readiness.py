import importlib.util
import json
from pathlib import Path
import pytest

spec = importlib.util.spec_from_file_location('prep_readiness', Path(__file__).parents[2] / 'cli/internal/prepare8/readiness.py')
readiness = importlib.util.module_from_spec(spec)
spec.loader.exec_module(readiness)


def evidence():
    return dict(schema_version=1, target_version='8.0.0', min_source_version='7.7.6',
                account_migration=dict(state='not_included', note_id='account_migration_not_included'),
                cli_min_version='7.7.6', docker_min='23.0.0', compose_min='2.20.0', notes=[])


def parse(raw):
    return readiness.parse_readiness(raw, target_commit='a'*40, source_version='7.7.6',
        cli_version='7.7.6', docker_version='24.0.0', compose_version='2.20.0')


def test_account_migration_not_included_is_nonblocking():
    result = parse(json.dumps(evidence()).encode())
    assert result['state'] == 'pass'
    assert result['account_migration'] == 'not_included'
    assert len(result['evidence_sha256']) == 64


@pytest.mark.parametrize('raw', [None, b'{}', b'{"schema_version":1,"schema_version":1}', b'x'*32769,
    b'{"schema_version": NaN}'])
def test_absent_or_invalid_is_unknown(raw):
    assert parse(raw)['state'] == 'unknown'


@pytest.mark.parametrize('change', [dict(schema_version=True), dict(extra=1), dict(notes=['unknown']),
    dict(docker_min='v23.0.0'), dict(min_source_version='8.0.1'), dict(target_version='8.1.0')])
def test_closed_schema(change):
    value=evidence(); value.update(change)
    assert parse(json.dumps(value).encode())['state'] == 'unknown'


def test_version_floor():
    value=evidence(); value['docker_min']='25.0.0'
    assert parse(json.dumps(value).encode())['state'] == 'fail'


def test_exact_commit_required():
    with pytest.raises(ValueError):
        readiness.parse_readiness(None, target_commit='main', source_version='7.7.6',
            cli_version='7.7.6', docker_version='24.0.0', compose_version='2.20.0')


def test_versioned_shared_fixture():
    fixture=json.loads((Path(__file__).parents[2]/'cli/internal/prepare8/testdata/readiness_v1.json').read_text())
    assert fixture['schema_version']==readiness.READINESS_SCHEMA_VERSION
    assert fixture['evidence_path']==readiness.EVIDENCE_PATH
    assert fixture['migration_note_ids']==readiness.MIGRATION_NOTE_IDS
    assert set(fixture['note_ids'])==readiness.NOTE_IDS
    assert parse(json.dumps(fixture['example']).encode())['state']=='pass'
