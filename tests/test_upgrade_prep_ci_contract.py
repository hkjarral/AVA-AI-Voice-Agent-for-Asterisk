"""Paired native-parser qualification is explicit in both CLI CI test jobs."""
from pathlib import Path
import pytest
import yaml


ROOT=Path(__file__).resolve().parents[1]


@pytest.mark.parametrize('filename',['ci.yml','regression-hardening.yml'])
def test_go_test_job_installs_only_pinned_parsers_and_sets_the_qualified_interpreter(filename):
    workflow=yaml.safe_load((ROOT/'.github/workflows'/filename).read_text())
    jobs=[job for job in workflow['jobs'].values() if any('go test ./...' in step.get('run','') and step.get('working-directory')=='cli' for step in job.get('steps',[]))]
    assert len(jobs)==1
    steps=jobs[0]['steps']
    python=[index for index,step in enumerate(steps) if step.get('uses','').startswith('actions/setup-python@') and str(step.get('with',{}).get('python-version'))=='3.11']
    dependencies=[index for index,step in enumerate(steps) if 'PyYAML==6.0.3' in step.get('run','') and 'AAVA_PREP_TEST_PYTHON' in step.get('run','') and 'sys.executable' in step.get('run','') and 'GITHUB_ENV' in step.get('run','')]
    tests=[index for index,step in enumerate(steps) if 'go test ./...' in step.get('run','') and step.get('working-directory')=='cli']
    assert len(python)==len(dependencies)==len(tests)==1
    assert python[0]<dependencies[0]<tests[0]
    install=steps[dependencies[0]]['run']
    assert '--no-deps PyYAML==6.0.3 python-dotenv==1.2.4' in install and 'requirements.txt' not in install
