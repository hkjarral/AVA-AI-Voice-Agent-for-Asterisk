"""The CI test union retains complete constraints and refuses silent pin drift."""
from pathlib import Path
import shutil

import pytest
from scripts.root_test_requirements import requirements, TEST_OVERRIDES

ROOT = Path(__file__).resolve().parents[1]


def test_complete_canonical_union_preserves_extras_and_compatible_constraints():
    result = requirements(ROOT)
    assert 'ruamel.yaml==0.19.1' in result
    assert 'markitdown[pdf,docx,xlsx]==0.1.9' in result
    assert 'passlib[bcrypt]==1.7.4' in result
    assert 'pydantic>=2.13.4' in result and 'pydantic==2.14.3' in result
    assert 'google-api-python-client>=2.198.0' in result
    assert 'google-api-python-client>=2.201.0' in result
    for relative in ('requirements.txt', 'requirements-dev.txt', 'admin_ui/backend/requirements.txt'):
        for raw in (ROOT / relative).read_text().splitlines():
            line = raw.split('#', 1)[0].strip()
            if line and line not in {value[1] for value in TEST_OVERRIDES.values()}:
                assert line in result
    for core, admin in TEST_OVERRIDES.values():
        assert core in result and admin not in result


@pytest.mark.parametrize('relative', ['requirements.txt', 'admin_ui/backend/requirements.txt'])
def test_changed_conflicting_pin_requires_explicit_review(tmp_path, relative):
    for source in ['requirements.txt', 'requirements-dev.txt', 'admin_ui/backend/requirements.txt']:
        target = tmp_path / source
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / source, target)
    target = tmp_path / relative
    target.write_text(target.read_text().replace('aiohttp==3.14.', 'aiohttp==3.15.'))
    with pytest.raises(ValueError, match='pin precedence: aiohttp'):
        requirements(tmp_path)
