"""Current-tree native qualifiers must use source metadata, not a historical release pin."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def source_release():
    return subprocess.check_output([sys.executable, str(ROOT/'scripts/build_prepare8_identity.py'),
                                    '--print-source-release'], cwd=ROOT, text=True).strip()


@pytest.mark.parametrize('step_name,argument', [
    ('Build packaged Admin for preparation qualification', 'AAVA_BUILD_VERSION'),
    ('Build packaged updater for its job-result boundary', 'AAVA_CLI_VERSION'),
])
def test_ci_native_image_builds_use_the_actual_source_version(tmp_path, step_name, argument):
    workflow = yaml.load((ROOT/'.github/workflows/ci.yml').read_text(), Loader=yaml.BaseLoader)
    steps = [step for job in workflow['jobs'].values() for step in job.get('steps', [])]
    script = next(step['run'] for step in steps if step.get('name') == step_name)
    fake = tmp_path/'docker'
    fake.write_text('#!/bin/sh\nprintf "%s\\0" "$@" >> "$DOCKER_ARGS"\n')
    fake.chmod(0o700)
    capture = tmp_path/'arguments'
    result = subprocess.run(['bash','-e','-c',script.replace('${{ github.sha }}','a'*40)],
        cwd=ROOT, env={**os.environ,'PATH':str(tmp_path)+os.pathsep+os.environ['PATH'],'DOCKER_ARGS':str(capture)},
        capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    arguments = capture.read_bytes().decode().split('\0')
    assert argument+'='+source_release() in arguments


def test_host_python_qualifier_accepts_the_current_tree_metadata():
    result = subprocess.run([sys.executable,'-B',str(ROOT/'tests/rigs/host_python_prerequisite.py')],
        cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert 'source identity' in result.stdout


def test_recovery_expected_identity_uses_selected_target_metadata(tmp_path):
    spec = importlib.util.spec_from_file_location('release_recovery_rig',ROOT/'tests/rigs/update_recover_identity.py')
    rig = importlib.util.module_from_spec(spec); spec.loader.exec_module(rig)
    commit = subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()
    def run(*args, **kwargs):
        return subprocess.check_output(args,cwd=ROOT,text=True)
    expected = rig.build_target_identity(run, ROOT, commit, tmp_path/'identity.json')
    assert expected['release'] == 'v'+source_release()
    assert expected['commit'] == commit
