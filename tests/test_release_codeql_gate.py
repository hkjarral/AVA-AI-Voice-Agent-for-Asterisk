"""Fixture-only release gate tests; no GitHub or credentials required."""
import json
import pytest
from scripts.check_release_codeql import evaluate, private_acceptance

SHA = 'a' * 40
RELEASE = 'v8.0.4'


def scan():
    return {'id': 12, 'tool': {'name': 'CodeQL'}, 'ref': 'refs/heads/main',
            'category': '/language:python', 'commit_sha': SHA, 'error': '', 'results_count': 3}


def alert(number=1, severity='high'):
    return {'tool': {'name': 'CodeQL'}, 'number': number, 'state': 'open',
            'rule': {'security_severity_level': severity}}


def acceptance():
    return {'sha': SHA, 'release': RELEASE, 'acceptances': [
        {'number': 1, 'reason': 'Explicit reviewed release exception', 'maintainer': 'owner'}]}


def test_clean_and_low_severity_pass():
    assert evaluate(SHA, [scan()], [alert(severity='low')], None, RELEASE) == 0


def test_preexisting_high_and_critical_fail_by_default():
    for severity in ('high', 'critical'):
        with pytest.raises(ValueError, match='Unaccepted'):
            evaluate(SHA, [scan()], [alert(severity=severity)], None, RELEASE)


def test_acceptance_is_per_item_and_exact_revision():
    assert evaluate(SHA, [scan()], [alert()], acceptance(), RELEASE) == 1
    with pytest.raises(ValueError, match='Unaccepted'):
        evaluate(SHA, [scan()], [alert(), alert(2)], acceptance(), RELEASE)
    for key, value in [('release', 'v8.0.5'), ('sha', 'b' * 40)]:
        document = acceptance()
        document[key] = value
        with pytest.raises(ValueError):
            evaluate(SHA, [scan()], [alert()], document, RELEASE)


@pytest.mark.parametrize('change', [{'commit_sha': 'b' * 40}, {'error': 'private error'},
                                    {'results_count': None}, {'category': 'other'}])
def test_missing_stale_or_failed_analysis_blocks(change):
    with pytest.raises(ValueError):
        evaluate(SHA, [{**scan(), **change}], [], None, RELEASE)


def test_latest_analysis_failure_cannot_hide_behind_old_success():
    newer = {**scan(), 'id': 13, 'error': 'failed'}
    with pytest.raises(ValueError):
        evaluate(SHA, [newer, scan()], [], None, RELEASE)


@pytest.mark.parametrize('reason', ['', '  ', None])
def test_empty_acceptance_reason_blocks(reason):
    document = acceptance()
    document['acceptances'][0]['reason'] = reason
    with pytest.raises(ValueError):
        evaluate(SHA, [scan()], [alert()], document, RELEASE)


def test_private_acceptance_permissions_and_symlinks(tmp_path):
    path = tmp_path / 'private.json'
    path.write_text(json.dumps(acceptance()))
    path.chmod(0o600)
    assert private_acceptance(path) == acceptance()
    path.chmod(0o644)
    with pytest.raises(ValueError):
        private_acceptance(path)
    path.chmod(0o600)
    link = tmp_path / 'link'
    link.symlink_to(path)
    with pytest.raises(OSError):
        private_acceptance(link)


def test_api_failure_does_not_echo_credentials(monkeypatch):
    from scripts import check_release_codeql as gate
    from types import SimpleNamespace
    monkeypatch.setattr(gate.subprocess, 'run', lambda *a, **kw: SimpleNamespace(
        returncode=1, stdout='SECRET', stderr='SECRET'))
    with pytest.raises(ValueError) as error:
        gate.api('commits/main')
    assert 'SECRET' not in str(error.value)


def test_invalid_json_and_main_race_fail_without_raw_output(monkeypatch, capsys):
    from scripts import check_release_codeql as gate
    monkeypatch.setattr(gate.sys, 'argv', ['gate', '--sha', SHA, '--release', RELEASE])
    monkeypatch.setattr(gate, 'api', lambda *a, **kw: (_ for _ in ()).throw(
        json.JSONDecodeError('SECRET', 'SECRET', 0)))
    assert gate.main() == 1
    assert 'SECRET' not in capsys.readouterr().err
    answers = iter([{'sha': SHA}, [scan()], [], {'sha': 'b' * 40}])
    monkeypatch.setattr(gate, 'api', lambda *a, **kw: next(answers))
    assert gate.main() == 1
    assert 'advanced' in capsys.readouterr().err
