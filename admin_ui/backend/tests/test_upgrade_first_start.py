"""First-start guidance preserves calls and recognizes historical reviewed upgrades."""
import pytest
from services import upgrade_first_start as first, upgrade_prep_gate as gate
from services.principal import Principal

ADMIN = Principal('user', 'fixture-admin', 'fixture', frozenset({'config.read','config.approve'}), True)

@pytest.fixture
def state(monkeypatch):
    value = {}
    monkeypatch.setattr(first, 'running_version', lambda: '8.0.0')
    monkeypatch.setattr(first.ui_preferences, 'read', lambda owner: value)
    monkeypatch.setattr(first.ui_preferences, 'update', lambda owner, patch: value.update(patch))
    return value

def test_missing_and_unreadable_preparation_shows_truthful_777_pointer(state, monkeypatch):
    monkeypatch.setattr(first, 'prepared_transition', lambda root: False)
    result = first.read(ADMIN)
    assert result['required'] is True
    assert '7.7.7 preparation' in result['detail'] and 'Calls keep working' in result['detail']
    monkeypatch.setattr(first, 'prepared_transition', lambda root: (_ for _ in ()).throw(ValueError('private fixture')))
    assert first.read(ADMIN) == result
    assert len(result['items']) == 7 and 'private fixture' not in str(result)

def test_acknowledgement_is_per_account_display_state_and_not_migration(state, monkeypatch):
    monkeypatch.setattr(first, 'prepared_transition', lambda root: False)
    assert first.acknowledge(ADMIN) == {'required':False, 'acknowledged':True}
    assert state == {first.KEY: True} and not first.read(ADMIN)['required']

def test_7x_runtime_does_not_show_or_read_upgrade_state(state, monkeypatch):
    monkeypatch.setattr(first, 'running_version', lambda: '7.7.7')
    monkeypatch.setattr(first, 'prepared_transition', lambda root: pytest.fail('7.x needs no first-start probe'))
    assert first.read(ADMIN) == {'required':False}

def test_completed_reviewed_transition_is_recognized_without_current_config_hashes(state, monkeypatch):
    binding = {'source_commit':'a'*40, 'target_commit':'b'*40, 'target_ref':'v8.0.0', 'settings_sha256':'historical-only'}
    record = {'record_id':'c'*32, 'request_id':'d'*32, 'binding':binding}
    job = {'status':'success', 'prep_request_id':record['request_id'], 'source_commit':binding['source_commit'],
           'target_commit':binding['target_commit'], 'resolved_target_commit':binding['target_commit'], 'preparation_generation':'historical-generation'}
    monkeypatch.setattr(gate, 'source_version', lambda root, commit: '8.0.0' if commit == 'b'*40 else '7.7.7')
    monkeypatch.setattr(gate, 'current_record', lambda *args: (record, {'state':'expired'}))
    monkeypatch.setattr(gate, 'record_jobs', lambda *args: [job])
    monkeypatch.setattr(gate, 'canonical', lambda name: type('Record', (), {'generation':staticmethod(lambda value:'historical-generation')})())
    assert first.read(ADMIN) == {'required':False}
    monkeypatch.setattr(gate, 'source_version', lambda root, commit: '8.0.0' if commit == 'b'*40 else '7.7.6')
    assert first.read(ADMIN)['required'] is True
    monkeypatch.setattr(gate, 'source_version', lambda root, commit: '8.0.0' if commit == 'b'*40 else '7.7.7')
    job['status'] = 'failed'
    assert first.read(ADMIN)['required'] is True
    job['status'] = 'success'; job['source_commit'] = 'e'*40
    assert first.read(ADMIN)['required'] is True

def test_endpoint_requires_admin_and_acknowledgement_requires_human(state, monkeypatch):
    from fastapi import FastAPI, Depends
    from fastapi.testclient import TestClient
    from services.principal import get_principal
    from services.route_policy import enforce
    from api import upgrade_first_start
    monkeypatch.setattr(first, 'prepared_transition', lambda root: False)
    app = FastAPI(dependencies=[Depends(enforce)])
    app.include_router(upgrade_first_start.router, prefix='/api/system')
    who = [ADMIN]; app.dependency_overrides[get_principal] = lambda:who[0]
    with TestClient(app) as client:
        assert client.get('/api/system/upgrade-first-start').headers['cache-control'] == 'no-store'
        who[0] = Principal('user','viewer','viewer',frozenset({'config.read'}),False)
        assert client.get('/api/system/upgrade-first-start').status_code == 403
        who[0] = Principal('token','token','token',frozenset({'config.approve'}),True)
        assert client.post('/api/system/upgrade-first-start/acknowledge').status_code == 403
        who[0] = ADMIN
        assert client.post('/api/system/upgrade-first-start/acknowledge').status_code == 200
