"""Preparation replay, runtime-version and private plan failure regressions."""
import json
import sys
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from api import system
from services import upgrade_prep_gate as gate


@pytest.mark.asyncio
@pytest.mark.parametrize('status', ['running', 'failed', 'success'])
async def test_distinct_submission_defers_to_target_admission(monkeypatch, status):
    record = dict(record_id='record', request_id='request', binding=dict(source_commit='a'*40, target_commit='b'*40))
    body = dict(ref='main')
    job = dict(job_id='old-job', status=status, prep_request_id='request',
               prep_submission_sha256=gate.digest(body), source_commit='a'*40, target_commit='b'*40)
    async def io(function, *args): return function(*args)
    monkeypatch.setattr(system, '_update_docker_io', io)
    monkeypatch.setattr(system, '_current_project_head_sha', lambda: 'a'*40)
    monkeypatch.setattr(gate, 'current_record', lambda *a: (record, dict(state='expired')))
    monkeypatch.setattr(gate, 'record_jobs', lambda *a: [job])
    assert await gate.replay_update('/fixture', dict(ref='release/7.7')) is None
    assert await gate.replay_update('/fixture', body) == 'old-job'


def evidence():
    return dict(schema_version=1, target_version='8.0.0', min_source_version='7.7.6',
                account_migration=dict(state='not_included', note_id='account_migration_not_included'),
                cli_min_version='7.7.6', docker_min='23.0.0', compose_min='2.20.0', notes=[])


@pytest.mark.parametrize('docker,compose', [('26.1.4+dfsg1', '2.27.1'), ('26.1.4', '2.27.1-desktop.1'), ('26.1.4~ce-1', '2.27.1+ds1')])
def test_runtime_suffixes_do_not_change_release_evidence(monkeypatch, docker, compose):
    readiness = gate.canonical('readiness')
    args = dict(target_commit='a'*40, source_version='7.7.6', cli_version='7.7.6', docker_version=docker, compose_version=compose)
    raw = evidence()
    assert readiness.parse_readiness(json.dumps(raw).encode(), **args)['state'] == 'pass'
    raw['docker_min'] = '23.0.0+vendor'
    assert readiness.parse_readiness(json.dumps(raw).encode(), **args)['state'] == 'unknown'
    monkeypatch.setitem(sys.modules, 'main', SimpleNamespace(app=SimpleNamespace(version='7.7.6')))
    values = iter([docker, 'v'+compose])
    monkeypatch.setattr(gate.subprocess, 'run', lambda *a, **kw: Mock(returncode=0, stdout=next(values).encode()))
    observed = gate.prerequisite_versions()
    assert observed['docker_version'] == docker
    assert observed['compose_version'] == compose


@pytest.mark.parametrize('output', ['fatal: unable to access https://user:SYNTHETIC_TOKEN@example.invalid/repo: denied', 'unclassified SYNTHETIC_TOKEN private source bytes'])
def test_plan_failure_never_echoes_private_child_output(output):
    detail = system._update_plan_failure_detail(host_root='/fixture', ref='release/7.7', include_ui=False, checkout=True, updater_output=output)
    assert 'SYNTHETIC_TOKEN' not in detail
    assert 'Recovery (run these commands in a host SSH shell)' in detail


@pytest.mark.parametrize('field,value', [
    ('source_version', '7.7.6+vendor'), ('cli_version', '7.7.6+vendor'),
    ('docker_version', '26.1'), ('docker_version', '26.1.4 untrusted'),
    ('compose_version', '2.27.1+' + 'x'*49),
    ('docker_version', '22.0.0+vendor'),
])
def test_runtime_acceptance_preserves_closed_versions_and_floors(field, value):
    args = dict(target_commit='a'*40, source_version='7.7.6', cli_version='7.7.6', docker_version='26.1.4', compose_version='2.27.1')
    args[field] = value
    expected = 'fail' if value == '22.0.0+vendor' else 'unknown'
    assert gate.canonical('readiness').parse_readiness(json.dumps(evidence()).encode(), **args)['state'] == expected


def test_generated_cli_source_identity_uses_old_git_compatible_cwd(tmp_path):
    import os
    import subprocess
    detail = system._update_plan_failure_detail(host_root='/fixture', ref='release/7.7', include_ui=False, checkout=True, updater_output='failure')
    assignment = next(line.strip().split('    && AAVA_CLI_SOURCE_VERSION=', 1)[0].rstrip('\\').strip() for line in detail.splitlines() if line.strip().startswith('AAVA_CLI_SOURCE_SHA='))
    source = tmp_path/'source with spaces'
    (source/'repo').mkdir(parents=True)
    fake_bin = tmp_path/'bin'
    fake_bin.mkdir()
    git = fake_bin/'git'
    git.write_text('#!/bin/sh\nfor arg do [ "$arg" != -C ] || exit 91; done\n[ "$PWD" = "$AAVA_CLI_SRC/repo" ] || exit 92\n[ "$1 $2 $3" = "rev-parse --verify HEAD^{commit}" ] || exit 93\nprintf "%s\\n" aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\n')
    git.chmod(0o755)
    env = dict(os.environ, AAVA_CLI_SRC=str(source), PATH=str(fake_bin)+os.pathsep+os.environ['PATH'])
    result = subprocess.run(['bash', '-ec', assignment+'\nprintf "%s" "$AAVA_CLI_SOURCE_SHA"'], env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout == 'a'*40
