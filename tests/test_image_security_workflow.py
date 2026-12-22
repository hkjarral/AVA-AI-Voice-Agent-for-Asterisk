"""Image security coverage includes optional Bot without weakening core gates."""
from pathlib import Path
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def workflow(name):
    return yaml.load((ROOT / '.github/workflows' / name).read_text(), Loader=yaml.BaseLoader)


def test_bot_build_uses_the_release_context_and_has_trigger_coverage():
    scan = workflow('trivy.yml')
    for event in ('push', 'pull_request'):
        assert 'ava_bot/**' in scan['on'][event]['paths']
        assert '.dockerignore' in scan['on'][event]['paths']
    steps = scan['jobs']['scan']['steps']
    build = next(s for s in steps if s['name'] == 'Build AVA Bot image')
    assert build['run'] == 'docker build -t ava-bot:${{ github.sha }} ./ava_bot'
    release = next(s for s in workflow('release-images.yml')['jobs']['build-and-push']['steps']
                   if s['name'] == 'Build and push AVA Bot')
    assert release['with']['context'] == './ava_bot'
    assert 'continue-on-error' not in build and 'if' not in build


def test_all_images_have_inventory_and_strict_fixable_critical_gate():
    steps = workflow('trivy.yml')['jobs']['scan']['steps']
    for image in ('ai-engine', 'local-ai-server', 'local-ai-server-full', 'updater', 'admin-ui', 'ava-bot'):
        scans = [s for s in steps if s.get('uses', '').startswith('aquasecurity/trivy-action@')
                 and s.get('with', {}).get('image-ref') == image + ':${{ github.sha }}']
        assert len(scans) == 2, image
        inventory = next(s for s in scans if s['with']['format'] == 'sarif')
        gate = next(s for s in scans if s['with']['format'] == 'table')
        assert inventory['with']['severity'] == 'CRITICAL,HIGH,MEDIUM'
        assert inventory['with']['scanners'] == 'vuln,secret,config'
        assert inventory['with']['exit-code'] == '0'
        assert gate['with']['severity'] == 'CRITICAL'
        assert gate['with']['scanners'] == 'vuln'
        assert gate['with']['exit-code'] == '1'
        for step in scans:
            assert step['with']['ignore-unfixed'] == 'true'
            assert step['with']['vuln-type'] == 'os,library'
            assert 'continue-on-error' not in step
    bot = [s for s in steps if s.get('with', {}).get('image-ref') == 'ava-bot:${{ github.sha }}']
    assert all('if' not in s for s in bot)


def test_bot_sarif_is_uploaded_and_retained_before_critical_gate_failure():
    steps = workflow('trivy.yml')['jobs']['scan']['steps']
    upload = next(s for s in steps if s.get('with', {}).get('category') == 'trivy-ava-bot')
    assert upload['uses'] == 'github/codeql-action/upload-sarif@v4'
    assert upload['if'] == "always() && steps.bot_inventory.outcome == 'success'"
    assert upload['with']['sarif_file'] == 'trivy-ava-bot.sarif'
    artifact = next(s for s in steps if s.get('uses', '').startswith('actions/upload-artifact@')
                    and 'trivy-ava-bot.sarif' in s['with']['path'].splitlines())
    assert artifact['if'] == "always() && steps.bot_inventory.outcome == 'success'"
    assert 'trivy-ava-bot.sarif' in artifact['with']['path'].splitlines()


def test_optional_bot_build_cannot_prevent_core_security_results():
    steps = workflow('trivy.yml')['jobs']['scan']['steps']
    bot_build = next(i for i, step in enumerate(steps) if step.get('name') == 'Build AVA Bot image')
    core = []
    for i, step in enumerate(steps):
        if step.get('name', '').startswith('Build ') and step['name'] != 'Build AVA Bot image':
            core.append(i)
        image = step.get('with', {}).get('image-ref', '')
        category = step.get('with', {}).get('category', '')
        if image and not image.startswith('ava-bot:'):
            core.append(i)
        if category and category != 'trivy-ava-bot':
            core.append(i)
        if step.get('uses', '').startswith('actions/upload-artifact@'):
            paths = step['with']['path'].splitlines()
            if any(path != 'trivy-ava-bot.sarif' for path in paths):
                core.append(i)
    assert core and max(core) < bot_build
    artifacts = [step['with']['name'] for step in steps
                 if step.get('uses', '').startswith('actions/upload-artifact@')]
    assert len(artifacts) == len(set(artifacts))


@pytest.mark.parametrize('bot_outcome,uploads', [('skipped', False), ('success', True), ('failure', False)])
def test_bot_receipts_require_its_own_completed_inventory(bot_outcome, uploads):
    steps = workflow('trivy.yml')['jobs']['scan']['steps']
    inventory = next(step for step in steps if step.get('name') == 'Scan AVA Bot image')
    assert inventory.get('id') == 'bot_inventory'
    assert 'if' not in inventory and 'continue-on-error' not in inventory
    bot_uploads = [step for step in steps if step.get('name') in (
        'Upload AVA Bot results to GitHub Security tab', 'Upload AVA Bot SARIF artifact')]
    assert len(bot_uploads) == 2
    for step in bot_uploads:
        condition = step['if'].replace('always()', 'true').replace('steps.bot_inventory.outcome', repr(bot_outcome))
        assert condition == f"true && {bot_outcome!r} == 'success'"
        assert (bot_outcome == 'success') is uploads
    gate = next(step for step in steps if step.get('name') == 'Gate AVA Bot image on fixable CRITICAL vulnerabilities')
    assert 'if' not in gate and 'continue-on-error' not in gate
    assert gate['with']['exit-code'] == '1'
    for step in steps:
        if step.get('with', {}).get('category', '').startswith('trivy-') and step not in bot_uploads:
            assert 'bot_inventory' not in step['if']


def test_stale_backend_dockerfile_is_explicitly_excluded_after_generic_reinclusion():
    patterns = [line.strip() for line in (ROOT / '.dockerignore').read_text().splitlines()
                if line.strip() and not line.startswith('#')]
    assert patterns.index('admin_ui/backend/Dockerfile') > patterns.index('!Dockerfile')
    assert not any(p.startswith('!admin_ui/backend/') for p in patterns)


def test_bot_upgrades_vulnerable_runtime_libraries_and_removes_unused_vendored_build_tools():
    dockerfile = (ROOT / 'ava_bot/Dockerfile').read_text()
    for package, floor in (
        ('libssl3t64', '3.5.10-1~deb13u1'),
        ('openssl', '3.5.10-1~deb13u1'),
        ('openssl-provider-legacy', '3.5.10-1~deb13u1'),
        ('libzstd1', '1.5.7+dfsg-1+deb13u1'),
    ):
        assert package in dockerfile and floor in dockerfile
    assert 'dpkg --compare-versions' in dockerfile
    assert dockerfile.index('pip install --no-cache-dir -r requirements.txt') < dockerfile.index('pip uninstall --yes setuptools')
    assert dockerfile.index('pip uninstall --yes setuptools') < dockerfile.index('pip check')


def test_melotts_preparation_triggers_both_image_workflows():
    helper = 'local_ai_server/prepare_melotts.py'
    for event in ('push', 'pull_request'):
        assert helper in workflow('trivy.yml')['on'][event]['paths']
    assert helper in workflow('local-ai-gpu-build.yml')['on']['pull_request']['paths']
