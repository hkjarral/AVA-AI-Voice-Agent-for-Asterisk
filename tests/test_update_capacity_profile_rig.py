"""The offline capacity rig must retain conservative floors for changed builds."""
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def rig(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location('capacity_rig', ROOT/'tests/rigs/update_capacity_profile.py')
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    for name in value.p.MEASURED_CPU_INPUTS:
        destination = tmp_path/name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes((ROOT/name).read_bytes())
    # A changed build is intentionally outside the immutable measured allowlist.
    compose = tmp_path/'docker-compose.yml'
    compose.write_text(compose.read_text()+'\n# synthetic unmeasured build input\n')
    monkeypatch.setattr(value, 'ROOT', tmp_path)
    real_output = subprocess.check_output

    def output(args, **kwargs):
        if args[:2] == ['docker', 'info']:
            return json.dumps(dict(OSType='linux', Architecture='amd64'))
        if args[:3] == ['docker', 'compose', 'version']:
            return '2.40.0\n'
        return real_output(args, **kwargs)

    monkeypatch.setattr(value.subprocess, 'check_output', output)
    monkeypatch.setattr(value.p, 'command', lambda *a, **kw: pytest.fail('unqualified inputs must not reach a measured Compose profile'))
    return value


def test_changed_release_inputs_pass_only_at_conservative_capacity(rig, capsys):
    original = dict(rig.p.MEASURED_CPU_INPUTS)
    rig.qualify()
    report = json.loads(capsys.readouterr().out)
    assert report['passed'] is True
    assert report['source_profile'] == 'unmeasured'
    assert 'docker-compose.yml' in report['unqualified_inputs']
    assert report['no_image_build'] and report['no_container_start']
    for profile in report['profiles'].values():
        assert profile == dict(profile='unmeasured', build_gib=25, local_ai_gib=16)
    assert rig.p.MEASURED_CPU_INPUTS == original


def test_rig_refuses_smaller_measured_profile_for_changed_inputs(rig, monkeypatch):
    monkeypatch.setattr(rig.p, 'local_ai_build_profile', lambda *a: 'default_cpu')
    with pytest.raises(AssertionError):
        rig.qualify()


@pytest.mark.parametrize('reduced_part', ['total', 'local_ai'])
def test_rig_refuses_reduced_conservative_capacity(rig, monkeypatch, reduced_part):
    real_requirements = rig.p.requirements

    def reduced(services, profile):
        result = real_requirements(services, profile)
        if reduced_part == 'total':
            result['disk'] -= rig.p.G
        else:
            next(row for row in result['components'] if row['name']=='local_ai_server')['bytes'] -= rig.p.G
        return result

    monkeypatch.setattr(rig.p, 'requirements', reduced)
    with pytest.raises(AssertionError):
        rig.qualify()
