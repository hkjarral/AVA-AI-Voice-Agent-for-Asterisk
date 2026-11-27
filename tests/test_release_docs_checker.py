"""Prepublication recovery placeholders never weaken published-release checks."""
import importlib.util
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parents[1] / 'scripts/check_release_docs.py'
PLACEHOLDER = 'REPLACE_WITH_VERIFIED_RELEASE_OR_RC_TAG'


@pytest.fixture
def release_project(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location('release_docs_checker', SOURCE)
    checker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(checker)
    monkeypatch.setattr(checker, 'ROOT', tmp_path)

    def build(unreleased='### Added\n\n- A reviewed correction.\n', ref=PLACEHOLDER, *, installation_ref='v7.7.5', extra_script=''):
        files = {
            'CHANGELOG.md': '# Changelog\n\n' + ('' if unreleased is None else '## [Unreleased]\n\n' + unreleased + '\n') +
                '## [7.7.5] - 2026-11-25\n\n- Published change.\n\n## [7.6.9] - 2026-10-01\n',
            'README.md': 'version-7.7.5-blue docs/INSTALLATION.md#upgrade-to-v775-existing-checkout',
            'src/__init__.py': '__version__ = "7.7.5"',
            'admin_ui/backend/main.py': 'from src import __version__\nversion=__version__,\nlegacy_app=FastAPI(version="7.7.5")',
            'docs/INSTALLATION.md': 'Guide (v7.7)\n## Upgrade to v7.7.5 (Existing Checkout)\nagent update --ref v7.7.5\nAAVA_RECOVERY_REF='+installation_ref,
            'docs/MIGRATION.md': '## Upgrade to v7.7.5\n',
            'SECURITY.md': '| 7.7.x   | :white_check_mark:\n| 7.6.x   | :white_check_mark:',
            'docs/ROADMAP.md': '**Latest Stable**: v7.7.5',
            'docs/contributing/README.md': '**Latest Stable Version:** 7.7.5',
            'scripts/README.md': '--ref v7.7.5',
            'scripts/update-recover.sh': "usage() {\n  cat <<'USAGE'\n  AAVA_RECOVERY_REF="+ref+"\nUSAGE\n}\n"+extra_script,
            'docs/CLI_TOOLS_GUIDE.md': 'agent update --ref v7.7.5',
            'docs/README.md': 'baselines/golden/v7.7.5-validation-matrix.md',
            'docs/baselines/golden/v7.7.5-validation-matrix.md': 'Reviewed matrix.',
        }
        for relative, text in files.items():
            target = tmp_path / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
        return checker
    return build


@pytest.mark.parametrize('body', ['### Added\n- A correction.', 'A reviewed correction.', '<!-- private note -->\n### Fixed\n- A correction.'])
def test_exact_help_placeholder_allowed_only_with_real_unreleased_content(release_project, body):
    assert release_project(unreleased=body).main() == 0


@pytest.mark.parametrize('body', [None, '', '\n\n', '### Added\n\n### Fixed\n', '<!-- - Not a release change. -->', '<!--\n- Not a release change.\n-->', '<!-- Unfinished comment', '[Unreleased]: https://example.invalid/compare', '---\n'])
def test_placeholder_refuses_absent_empty_or_noncontent_unreleased_section(release_project, body):
    assert release_project(unreleased=body).main() == 1


def test_commented_or_fenced_fake_unreleased_header_does_not_open_the_gate(release_project):
    checker = release_project(unreleased=None)
    changelog = checker.ROOT / 'CHANGELOG.md'
    released = changelog.read_text()
    for fake in ('<!--\n## [Unreleased]\n- Not active.\n-->\n', '```markdown\n## [Unreleased]\n- Example only.\n```\n'):
        changelog.write_text(fake + released)
        assert checker.main() == 1


@pytest.mark.parametrize('body', [None, '', '### Added\n', '<!-- No changes. -->', '- More development.'])
def test_exact_latest_release_help_ref_stays_valid_in_both_states(release_project, body):
    assert release_project(unreleased=body, ref='v7.7.5').main() == 0


def test_installation_ref_stays_strict_even_during_development(release_project, capsys):
    assert release_project(installation_ref=PLACEHOLDER).main() == 1
    assert 'docs/INSTALLATION.md: missing pinned recovery command' in capsys.readouterr().err


@pytest.mark.parametrize('ref', ['main', 'v7.7.4', PLACEHOLDER+'_TYPO', "'"+PLACEHOLDER+"'"])
def test_no_other_help_ref_is_a_prepublication_exception(release_project, ref):
    assert release_project(ref=ref).main() == 1


def test_comment_outside_help_cannot_supply_a_release_pin(release_project):
    checker = release_project(ref='main', extra_script='# AAVA_RECOVERY_REF=v7.7.5\n')
    assert checker.main() == 1


def test_published_pin_cannot_hide_an_unresolved_placeholder(release_project):
    checker = release_project(unreleased='', ref='v7.7.5\n  AAVA_RECOVERY_REF='+PLACEHOLDER)
    assert checker.main() == 1
