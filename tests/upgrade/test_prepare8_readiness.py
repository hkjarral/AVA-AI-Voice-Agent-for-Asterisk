import importlib.util
import json
from pathlib import Path
import pytest

spec = importlib.util.spec_from_file_location('prep_readiness', Path(__file__).parents[2] / 'cli/internal/prepare8/readiness.py')
readiness = importlib.util.module_from_spec(spec)
spec.loader.exec_module(readiness)


def evidence():
    return dict(schema_version=1, target_version='8.0.0', min_source_version='7.7.7',
                account_migration=dict(state='not_included', note_id='account_migration_not_included'),
                cli_min_version='7.7.6', docker_min='23.0.0', compose_min='2.20.0', notes=[])


def parse(raw):
    return readiness.parse_readiness(raw, target_commit='a'*40, source_version='7.7.7',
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
        readiness.parse_readiness(None, target_commit='main', source_version='7.7.7',
            cli_version='7.7.6', docker_version='24.0.0', compose_version='2.20.0')


def test_versioned_shared_fixture():
    fixture=json.loads((Path(__file__).parents[2]/'cli/internal/prepare8/testdata/readiness_v1.json').read_text())
    assert fixture['schema_version']==readiness.READINESS_SCHEMA_VERSION
    assert fixture['evidence_path']==readiness.EVIDENCE_PATH
    assert fixture['migration_note_ids']==readiness.MIGRATION_NOTE_IDS
    assert set(fixture['note_ids'])==readiness.NOTE_IDS
    assert parse(json.dumps(fixture['example']).encode())['state']=='pass'


@pytest.mark.parametrize('cli,state',[('8.0.0-rc1','pass'),('8.0.0-beta2','pass'),('8.0.0-alpha1','pass'),('7.7.6-rc1','fail'),('7.7.7-rc1','pass'),('8.0.0-dev','unknown'),('8.0.0-rc','unknown'),('8.0.0-rc01','unknown'),('8.0.0-rc1+build','unknown'),('v8.0.0-rc1','unknown')])
def test_observed_cli_prereleases_use_stable_floor_ordering(cli,state):
    result=readiness.parse_readiness(json.dumps(evidence()).encode(),target_commit='a'*40,
        source_version='7.7.7',cli_version=cli,docker_version='24.0.0',compose_version='2.20.0')
    assert result['state']==state


@pytest.mark.parametrize('field',['target_version','min_source_version','cli_min_version','docker_min','compose_min'])
def test_release_declarations_remain_stable_only(field):
    value=evidence();value[field]+='-rc1'
    assert parse(json.dumps(value).encode())['state']=='unknown'


def test_observed_source_prerelease_remains_unknown():
    assert readiness.parse_readiness(json.dumps(evidence()).encode(),target_commit='a'*40,
        source_version='7.7.7-rc1',cli_version='8.0.0-rc1',docker_version='24.0.0',compose_version='2.20.0')['state']=='unknown'


@pytest.mark.parametrize('tree,manifest,state',[
    ('8.0.0','8.0.0','pass'), ('8.0.1','8.0.1','pass'),
    ('8.0.1','8.0.0','unknown'), ('8.0.0','8.0.1','unknown'),
    ('8.0.2','8.0.2','pass'), ('8.0.2','8.0.1','unknown'), ('8.0.1','8.0.2','unknown'),
    ('8.0.3','8.0.3','pass'), ('8.0.3','8.0.2','unknown'), ('8.0.2','8.0.3','unknown'),
    ('8.0.4','8.0.4','pass'), ('8.0.4','8.0.3','unknown'), ('8.0.3','8.0.4','unknown'),
    ('8.0.5','8.0.5','pass'), ('8.0.5','8.0.4','unknown'), ('8.0.4','8.0.5','unknown'),
    ('8.0.6','8.0.6','unknown'), (None,'8.0.1','unknown')])
def test_readiness_matches_the_selected_release_tree(tree,manifest,state):
    raw = json.dumps(dict(evidence(),target_version=manifest)).encode()
    result = readiness.parse_readiness(raw, target_commit='a'*40, target_version=tree,
        source_version='7.7.7', cli_version='8.0.1', docker_version='24.0.0', compose_version='2.20.0')
    assert result['state'] == state
    assert bool(result['evidence_sha256']) == (state == 'pass')
