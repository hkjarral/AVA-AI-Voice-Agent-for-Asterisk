"""Dry-run uses the production signer's read-only path and never sends a request."""
import sys
from types import SimpleNamespace

import pytest
from tests.agent_evals import run
from tests.agent_evals.replay_core import TOOLS


@pytest.fixture
def environment(monkeypatch):
    calls = []
    class Unavailable(Exception):
        pass
    pairing = SimpleNamespace(pairing_status=lambda: 'paired', PairingUnavailable=Unavailable,
        signed_json_request=lambda *args: calls.append(args) or (b'private-body', {'private-header': 'private-value'}))
    targets = SimpleNamespace(model_loopback_targets=lambda path: ['http://127.0.0.1:15000' + path])
    monkeypatch.setitem(sys.modules, 'services', SimpleNamespace(engine_pairing=pairing, pairing_checks=targets))
    monkeypatch.setitem(sys.modules, 'assistant.settings', SimpleNamespace(settings=lambda: {'enabled': True, 'provider': 'synthetic_llm'}))
    monkeypatch.setitem(sys.modules, 'src.core.assistant_model', SimpleNamespace(_MODEL_TOOLS=set(TOOLS)))
    monkeypatch.setattr(run.scenario, 'load_all', lambda *args, **kwargs: [])
    monkeypatch.setattr(run.os, 'geteuid', lambda: 1000)
    monkeypatch.setattr(run.os, 'getegid', lambda: 1000)
    return pairing, targets, calls


def check():
    return run.check(SimpleNamespace(scenarios='synthetic', tags=None, ids=None))


def test_missing_signer_fails_without_constructing_or_printing_sensitive_data(environment, capsys):
    pairing, _, calls = environment
    pairing.pairing_status = lambda: 'not_paired'
    assert check() == 1
    text = capsys.readouterr().out
    assert "not ready: the Admin's engine pairing material is unavailable to uid 1000 (the live run must run as the Admin app user; use scripts/agent-evals-live.sh)" in text
    assert 'uid 1000' in text and 'gid 1000' in text
    assert calls == []


@pytest.mark.parametrize('failure', ['unavailable', 'signing', 'no_loopback'])
def test_present_but_unusable_signer_is_fixed_not_ready(environment, capsys, failure):
    pairing, targets, calls = environment
    if failure == 'unavailable':
        pairing.pairing_status = lambda: 'unavailable'
    elif failure == 'no_loopback':
        targets.model_loopback_targets = lambda path: []
    else:
        def refuse(*args):
            raise pairing.PairingUnavailable('do not print private details')
        pairing.signed_json_request = refuse
    assert check() == 1
    text = capsys.readouterr().out
    assert 'not ready: pairing material exists but cannot be used as uid 1000' in text
    assert 'private' not in text


def test_paired_constructs_once_for_configured_live_path_and_discards_result(environment, capsys):
    _, _, calls = environment
    assert check() == 0
    assert len(calls) == 1
    method, target, payload = calls[0]
    assert method == 'POST' and target == 'http://127.0.0.1:15000/assistant/complete'
    assert payload['tools'] == [] and payload['messages'][0]['content'].startswith('Synthetic')
    text = capsys.readouterr().out
    assert 'check ok' in text and 'uid 1000' in text and 'gid 1000' in text
    assert 'private' not in text and 'Synthetic' not in text and '127.0.0.1' not in text


def test_missing_admin_backend_is_reported_as_an_import_failure(environment, capsys, monkeypatch):
    def unavailable(uid):
        raise ImportError('synthetic missing backend')
    monkeypatch.setattr(run, '_signer_check', unavailable)
    assert check() == 1
    text = capsys.readouterr().out
    assert 'not ready: the Admin backend could not be imported (run inside the admin_ui container)' in text
    assert 'pairing material exists' not in text
