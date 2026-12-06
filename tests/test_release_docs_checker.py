"""Prepublication recovery placeholders never weaken published-release checks."""
import importlib.util
import re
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


def candidate_project(release_project, *, heading='Unreleased', source_version='7.7.6', notes=None):
    checker = release_project(unreleased='', ref='v7.7.5')
    for path in checker.ROOT.rglob('*'):
        if path.is_file():
            path.write_text(path.read_text().replace('7.7.5', '7.7.6').replace('v775', 'v776'))
    changelog = checker.ROOT/'CHANGELOG.md'
    changelog.write_text(changelog.read_text().replace('## [7.7.6] - 2026-11-25', '## [7.7.6] - '+heading))
    (checker.ROOT/'admin_ui/backend/main.py').write_text('app=FastAPI(version="'+source_version+'")\n')
    old = checker.ROOT/'docs/baselines/golden/v7.7.5-validation-matrix.md'
    old.rename(old.with_name('v7.7.6-validation-matrix.md'))
    target = checker.ROOT/'docs/releases/v7.7.6.md'
    target.parent.mkdir(parents=True)
    target.write_text(publication_notes() if notes is None else notes)
    return checker


def test_candidate_heading_matches_source_version_without_inventing_date(release_project):
    assert candidate_project(release_project).main() == 0


def test_release_mode_rejects_undated_candidate(release_project):
    assert candidate_project(release_project).main(release=True) == 1


@pytest.mark.parametrize('source_version', ['7.7.5', '8.0.0'])
@pytest.mark.parametrize('release', [False, True])
def test_undated_version_must_match_source_version(release_project, source_version, release):
    assert candidate_project(release_project, source_version=source_version).main(release=release) == 1


@pytest.mark.parametrize('marker', ['<<TBD: release commit SHA>>', '<<TBD: release date>>', '<<TBD: digest>>', '<<TBD: security disposition>>'])
def test_release_mode_rejects_each_release_notes_placeholder(release_project, marker):
    checker = candidate_project(release_project, heading='2026-12-03', notes=marker)
    assert checker.main() == 0
    assert checker.main(release=True) == 1


def test_release_mode_accepts_dated_complete_notes_and_empty_generic_unreleased(release_project):
    assert candidate_project(release_project, heading='2026-12-03').main(release=True) == 0


def test_release_mode_refuses_nonempty_generic_unreleased(release_project):
    checker = candidate_project(release_project, heading='2026-12-03')
    path = checker.ROOT/'CHANGELOG.md'
    path.write_text(path.read_text().replace('## [Unreleased]\n', '## [Unreleased]\n\n- Still developing.\n', 1))
    assert checker.main(release=True) == 1


POST_FIELDS = (
    'GHCR ai-engine index digest', 'GHCR local-ai-server index digest',
    'GHCR admin-ui index digest', 'GHCR updater index digest',
    'CLI tag workflow URL', 'Images tag workflow URL',
)


def publication_notes(*, published=False):
    metadata = ('# Release notes\n\n- Release date: 2026-12-03\n'
                '- Source commit: ' + 'a' * 40 + '\n'
                '- Security disposition: Assessment complete; see the release security record.\n\n')
    lines = ['## Post-publication verification']
    for name in POST_FIELDS:
        value = ('sha256:' + 'b' * 64 if 'digest' in name else
                 'https://github.com/example/project/actions/runs/123') if published else '<<TBD: ' + name + '>>'
        lines.append('- ' + name + ': ' + value)
    return metadata + '\n'.join(lines) + '\n'


def test_prepublication_allows_only_named_postpublication_facts(release_project):
    checker = candidate_project(release_project, heading='2026-12-03', notes=publication_notes())
    assert checker.main(release=True) == 0
    assert checker.main(verify_published=True) == 1


def test_published_mode_accepts_complete_digest_and_workflow_evidence(release_project):
    checker = candidate_project(release_project, heading='2026-12-03', notes=publication_notes(published=True))
    assert checker.main(verify_published=True) == 0


@pytest.mark.parametrize('name,value', [('Release date','2026-12-03'), ('Source commit','a'*40), ('Security disposition','Assessment complete; see the release security record.')])
def test_required_prepublication_fact_cannot_move_into_post_section(release_project, name, value):
    notes = publication_notes().replace('- '+name+': '+value+'\n', '')
    notes += '- '+name+': '+value+'\n'
    checker = candidate_project(release_project, heading='2026-12-03', notes=notes)
    assert checker.main(release=True) == 1


@pytest.mark.parametrize('marker', ['<<TBD: release date>>','<<TBD: source SHA>>','<<TBD: security disposition>>','<<TBD: contributor credit>>'])
def test_foreign_placeholder_cannot_hide_as_a_named_post_fact(release_project, marker):
    notes = publication_notes().replace('<<TBD: GHCR ai-engine index digest>>',marker)
    checker = candidate_project(release_project, heading='2026-12-03', notes=notes)
    assert checker.main(release=True) == 1


@pytest.mark.parametrize('change', ['missing_section','duplicate_section','unknown_field','outside_marker','bad_date','missing_source','bad_digest','bad_url_host','url_userinfo'])
def test_publication_contract_rejects_invalid_sections_and_metadata(release_project, change):
    notes = publication_notes(published=True)
    if change=='missing_section': notes=notes.split('## Post-publication verification')[0]
    elif change=='duplicate_section': notes+='\n## Post-publication verification\n'
    elif change=='unknown_field': notes+='- Other evidence: completed\n'
    elif change=='outside_marker': notes='<<TBD: required prepublication fact>>\n'+notes
    elif change=='bad_date': notes=notes.replace('2026-12-03','2026-12-04')
    elif change=='missing_source': notes=notes.replace('- Source commit: '+'a'*40+'\n','')
    elif change=='bad_digest': notes=notes.replace('sha256:'+'b'*64,'sha256:short',1)
    elif change=='bad_url_host': notes=notes.replace('https://github.com/','https://github.com.example.invalid/',1)
    else: notes=notes.replace('https://github.com/','https://user@github.com/',1)
    checker = candidate_project(release_project, heading='2026-12-03', notes=notes)
    assert checker.main(release=True)==1
    assert checker.main(verify_published=True)==1


def test_postpublication_section_remains_bounded(release_project):
    notes=publication_notes()+'x'*65537
    checker=candidate_project(release_project, heading='2026-12-03', notes=notes)
    assert checker.main(release=True)==1



def test_actual_candidate_notes_transition_allows_pending_explanatory_prose(release_project):
    notes = (SOURCE.parents[1]/'docs/releases/v7.7.6.md').read_text()
    notes = notes.replace('<<TBD: release date>>', '2026-12-03')
    notes = notes.replace('<<TBD: reviewed source commit SHA>>', 'c'*40)
    notes = notes.replace('<<TBD: v7.7.6 security disposition>>', 'Assessment complete; see the approved release security record.')
    # Once the real notes are dated and published, put them back into the
    # pre-publication state this test exercises: fixture heading date, and the
    # six build facts as placeholders.
    notes = re.sub(r'^- Release date: .*$', '- Release date: 2026-12-03', notes, flags=re.MULTILINE)
    for name in POST_FIELDS:
        notes = re.sub(r'^- ' + re.escape(name) + r': .*$', '- ' + name + ': <<TBD: ' + name + '>>', notes, flags=re.MULTILINE)
    assert 'allowed to remain\npending after the pre-publication check' in notes
    checker = candidate_project(release_project, heading='2026-12-03', notes=notes)
    assert checker.main(release=True) == 0
    assert checker.main(verify_published=True) == 1
    for name in POST_FIELDS:
        value = 'sha256:'+'d'*64 if 'digest' in name else 'https://github.com/example/project/actions/runs/456'
        notes = notes.replace('<<TBD: '+name+'>>', value)
    (checker.ROOT/'docs/releases/v7.7.6.md').write_text(notes)
    assert checker.main(verify_published=True) == 0


@pytest.mark.parametrize('value', ['', 'PENDING', 'Pending owner decision', 'Unknown', '<<TBD: security decision>>', '<PENDING_SECURITY>', 'REPLACE_WITH_DECISION'])
def test_security_metadata_cannot_be_empty_or_a_known_placeholder(release_project, value):
    notes=publication_notes().replace('Assessment complete; see the release security record.',value)
    checker=candidate_project(release_project, heading='2026-12-03', notes=notes)
    assert checker.main(release=True)==1


def test_release_mode_rejects_placeholder_in_current_changelog_section(release_project):
    checker = candidate_project(release_project, heading='2026-12-03')
    path = checker.ROOT / 'CHANGELOG.md'
    path.write_text(path.read_text().replace(
        '## [7.7.6] - 2026-12-03\n',
        '## [7.7.6] - 2026-12-03\n\nCandidate release head `<<TBD: release commit SHA>>`.\n', 1))
    assert checker.main() == 0
    assert checker.main(release=True) == 1
    assert checker.main(verify_published=True) == 1


@pytest.mark.parametrize('fence', ['```markdown\n## Example heading\n```\n', '~~~\n## Example heading\n~~~\n'])
def test_fenced_example_heading_does_not_end_the_current_changelog_section(release_project, fence):
    checker = candidate_project(release_project, heading='2026-12-03')
    path = checker.ROOT / 'CHANGELOG.md'
    path.write_text(path.read_text().replace(
        '## [7.7.6] - 2026-12-03\n',
        '## [7.7.6] - 2026-12-03\n\n' + fence + '\nCandidate release head `<<TBD: release commit SHA>>`.\n', 1))
    assert checker.main(release=True) == 1


def test_placeholder_in_an_older_changelog_section_does_not_block_publication(release_project):
    checker = candidate_project(release_project, heading='2026-12-03')
    path = checker.ROOT / 'CHANGELOG.md'
    path.write_text(path.read_text().replace(
        '## [7.6.9] - 2026-10-01\n',
        '## [7.6.9] - 2026-10-01\n\n- Historical note `<<TBD: never filled>>`.\n', 1))
    assert checker.main(release=True) == 0


def test_first_hop_bootstrap_remains_release_pinned_without_old_cli_command(release_project):
    checker = candidate_project(release_project)
    installation = checker.ROOT / 'docs/INSTALLATION.md'
    installation.write_text(installation.read_text().replace(
        'agent update --ref v7.7.6',
        'Use the target-versioned recovery bootstrap before the first hop.'))
    assert checker.main() == 0
    installation.write_text(installation.read_text().replace(
        'AAVA_RECOVERY_REF=v7.7.6', 'AAVA_RECOVERY_REF=main'))
    assert checker.main() == 1


@pytest.mark.parametrize('mode', ['default', 'release', 'published'])
@pytest.mark.parametrize('declared,allowed', [('7.7.6', True), ('7.7.5', False), ('8.0.0', False)])
def test_imported_openapi_version_keeps_strict_latest_in_every_mode(release_project, capsys, mode, declared, allowed):
    checker = candidate_project(release_project, heading='2026-12-03', notes=publication_notes(published=True))
    (checker.ROOT/'admin_ui/backend/main.py').write_text('from src import __version__\napp = FastAPI(version=__version__)\n')
    (checker.ROOT/'src/__init__.py').write_text('__version__ = "'+declared+'"\n')
    result = checker.main(release=mode!='default', verify_published=mode=='published')
    assert result == (0 if allowed else 1)
    if not allowed:
        assert 'admin_ui/backend/main.py (src/__init__.py' in capsys.readouterr().err


@pytest.mark.parametrize('main,metadata', [
    ('app=FastAPI(version=compute_version())', '__version__="7.7.5"'),
    ('from src import __version__\napp=FastAPI(version=__version__)', 'other="7.7.5"'),
    ('from src import __version__\napp=FastAPI(version=__version__)', '__version__=7'),
    ('from src import __version__\napp=FastAPI(version=__version__)', '__version__="7.7.5"\n__version__="8.0.0"'),
])
def test_unsupported_openapi_version_names_the_file(release_project, capsys, main, metadata):
    checker = release_project()
    (checker.ROOT/'admin_ui/backend/main.py').write_text(main)
    (checker.ROOT/'src/__init__.py').write_text(metadata)
    assert checker.main() == 1
    assert 'admin_ui/backend/main.py' in capsys.readouterr().err
