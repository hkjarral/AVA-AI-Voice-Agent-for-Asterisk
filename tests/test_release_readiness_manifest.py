"""The shipped target manifest is consumed by the real immutable-tree Admin gate."""
import ast
import hashlib
import json
from pathlib import Path
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / 'updater/upgrade-readiness.json'
EXPECTED = {
    'schema_version': 1, 'target_version': '8.0.3', 'min_source_version': '7.7.7',
    'account_migration': {'state': 'included', 'note_id': 'account_migration_included'},
    'cli_min_version': '7.7.6', 'docker_min': '23.0.0', 'compose_min': '2.0.0', 'notes': [],
}


def test_shipping_manifest_matches_source_and_closed_release_contract():
    data = json.loads(MANIFEST.read_bytes())
    assert data == EXPECTED
    source = ast.parse((ROOT / 'src/__init__.py').read_text())
    version = next(ast.literal_eval(n.value) for n in source.body if isinstance(n, ast.Assign)
                   and any(isinstance(t, ast.Name) and t.id == '__version__' for t in n.targets))
    assert data['target_version'] == version


@pytest.fixture
def committed_target(tmp_path):
    def git(*args):
        return subprocess.check_output(['git', '-C', str(tmp_path), *args], text=True).strip()
    git('init', '-q')
    files = {'updater/upgrade-readiness.json': MANIFEST.read_bytes(),
             'admin_ui/backend/main.py': b'from src import __version__\napp=FastAPI(version=__version__)\n',
             'src/__init__.py': (ROOT / 'src/__init__.py').read_bytes()}
    for name, raw in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    git('add', '--', *files)
    git('-c', 'user.name=Synthetic fixture', '-c', 'user.email=fixture@example.invalid',
        'commit', '--no-gpg-sign', '-qm', 'Synthetic target')
    return tmp_path, git('rev-parse', 'HEAD'), git


def test_admin_gate_reads_committed_manifest_only_after_an_8_tag_exists(committed_target):
    from services import upgrade_prep_gate as gate
    root, commit, git = committed_target
    selection = {'schema_version': 1, 'mode': 'advanced', 'ref': commit}
    unavailable = gate.resolve_target(root, selection, lambda _: commit)
    assert unavailable['state'] == 'resolved' and unavailable['readiness_raw'] is None
    # Only a synthetic local fixture tag; never create/publish a real release tag.
    git('-c', 'tag.gpgSign=false', 'tag', 'v8.0.3-rc1')
    (root / 'updater/upgrade-readiness.json').write_text('{"invalid_worktree":true}')
    target = gate.resolve_target(root, selection, lambda _: commit)
    raw = MANIFEST.read_bytes()
    assert target['version'] == '8.0.3' and target['readiness_raw'] == raw
    result = gate.canonical('readiness').parse_readiness(raw, target_commit=commit, target_version=target['version'],
        source_version='7.7.7', cli_version='7.7.6', docker_version='23.0.0', compose_version='2.0.0')
    assert result['state'] == 'pass' and result['account_migration'] == 'included'
    assert result['evidence_sha256'] == hashlib.sha256(raw).hexdigest()


@pytest.mark.parametrize('field,value', [('source_version','7.7.6'),('cli_version','7.7.5'),
                                        ('docker_version','22.0.0'),('compose_version','1.29.2')])
def test_shipped_manifest_does_not_waive_actual_prerequisite_floors(field, value):
    from services import upgrade_prep_gate as gate
    versions = dict(source_version='7.7.7', cli_version='7.7.6', docker_version='23.0.0', compose_version='2.0.0')
    versions[field] = value
    result = gate.canonical('readiness').parse_readiness(
        MANIFEST.read_bytes(), target_commit='a'*40, target_version='8.0.3', **versions)
    assert result['state'] == 'fail' and result['reason'] == 'target_prerequisites_not_met'
