"""Trusted preparation GET uses real legacy sessions and no request facts."""
import importlib
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def site(tmp_path, monkeypatch):
    tmp_path = tmp_path/'web'
    import auth
    import settings
    from services import upgrade_prep
    source = tmp_path/'config/users.json'
    source.parent.mkdir(parents=True)
    source.write_text(json.dumps({'legacy-operator': {
        'username': 'legacy-operator', 'hashed_password': auth.get_password_hash('example-safe-password'),
        'disabled': False, 'must_change_password': False}}))
    monkeypatch.setattr(auth, 'USERS_PATH', str(source))
    monkeypatch.setattr(settings, 'PROJECT_ROOT', str(tmp_path))
    monkeypatch.setattr(settings, 'ENV_PATH', str(tmp_path/'.env'))
    monkeypatch.setenv('AGENTS_DB_PATH', str(tmp_path/'data/agents.db'))
    monkeypatch.setenv('AAVA_MEDIA_DIR', str(tmp_path/'media'))
    monkeypatch.setenv('AAVA_MODELS_DIR', str(tmp_path/'models'))
    main = importlib.import_module('main')
    calls = []
    async def collect(*args, **kwargs):
        calls.append((args, kwargs))
        return {'observations': {
            'accounts': {'state':'pass','reason':'accounts_readable','checked_at':'2026-11-27T00:00:00Z','counts':{'accounts':1}},
            'active_calls': {'state':'pass','reason':'calls_idle','checked_at':'2026-11-27T00:00:00Z','reachable':True,'counts':{'active_calls':0}}},
            'engine_identity': {'example-private':'must-never-escape'}}
    monkeypatch.setattr(upgrade_prep, 'read_installed_preparation_observations', collect)
    monkeypatch.setattr(upgrade_prep, 'installed_engine_profile', lambda: {'example':'server-derived'})
    token = auth.create_access_token({'sub':'legacy-operator'})
    return TestClient(main.app), source, calls, {'Authorization':'Bearer '+token}, tmp_path


@pytest.mark.parametrize('kind,status', [('anonymous',401),('invalid',401),('removed',401),('disabled',403),('rotation',403)])
def test_real_legacy_auth_refuses_before_collection(site, kind, status):
    client, source, calls, headers, _ = site
    if kind == 'anonymous': headers = {}
    elif kind == 'invalid': headers = {'Authorization':'Bearer example-invalid-token'}
    else:
        rows = json.loads(source.read_text())
        if kind == 'removed': rows = {}
        elif kind == 'disabled': rows['legacy-operator']['disabled'] = True
        else: rows['legacy-operator']['must_change_password'] = True
        source.write_text(json.dumps(rows))
    assert client.get('/api/upgrade-prep/8', headers=headers).status_code == status
    assert calls == []


def test_enabled_legacy_user_gets_only_canonical_report_from_server_inputs(site):
    client, source, calls, headers, root = site
    response = client.get('/api/upgrade-prep/8', headers=headers)
    assert response.status_code == 200
    assert response.headers['cache-control'] == 'no-store'
    value = response.json()
    fixture = Path(__file__).resolve().parents[2]/'frontend/src/components/upgradePrep/fixtures/partial-report.json'
    assert value == json.loads(fixture.read_text())
    assert set(value) == {'schema_version','items','can_record','can_upgrade'}
    assert value['can_record'] is False and value['can_upgrade'] is False
    assert len(value['items']) == 7
    assert all(item['state']=='not_checked' and item['checked_at'] is None
               for item in value['items'] if item['id'] in {'server','ownership','backup','target'})
    assert 'must-never-escape' not in response.text and 'engine_identity' not in response.text
    assert len(calls) == 1
    args, kwargs = calls[0]
    assert tuple(map(Path,args)) == (root,root/'data/agents.db',source)
    assert kwargs == {'engine_profile':{'example':'server-derived'}}


@pytest.mark.parametrize('url,body', [('/api/upgrade-prep/8?root=/example',None),('/api/upgrade-prep/8?checked_at=2020',None),('/api/upgrade-prep/8',b'{}'),('/api/upgrade-prep/8',b'x'*70000)])
def test_request_cannot_supply_preparation_inputs(site,url,body):
    client, _, calls, headers, _ = site
    assert client.request('GET',url,headers=headers,content=body).status_code == 422
    assert calls == []


from services.upgrade_prep import read_installed_preparation_observations as REAL_COLLECT
from tests import test_upgrade_prep_engine as engine_fixtures

# Reuse the existing real synthetic Unix/HTTP fixture, not another transport.
installed_engine = engine_fixtures.installed


@pytest.mark.asyncio
@pytest.mark.parametrize('ending', ['disconnect', 'cancel', 'cancel_repeated'])
async def test_actual_asgi_route_reaps_real_child_before_finishing(site, installed_engine, monkeypatch, ending):
    import asyncio
    import threading
    import auth
    import settings
    from services import upgrade_prep
    client, source, _, headers, _ = site
    installed_engine['source'].write_bytes(source.read_bytes())
    monkeypatch.setattr(auth,'USERS_PATH',str(installed_engine['source']))
    monkeypatch.setattr(settings,'PROJECT_ROOT',str(installed_engine['root']))
    monkeypatch.setenv('AGENTS_DB_PATH',str(installed_engine['database']))
    monkeypatch.setattr(upgrade_prep,'read_installed_preparation_observations',REAL_COLLECT)
    monkeypatch.setattr(upgrade_prep,'installed_engine_profile',lambda:installed_engine['profile'])
    installed_engine['hold'] = threading.Event()
    processes = []
    cleanup_started = asyncio.Event()
    cleanup_release = asyncio.Event()
    spawn = asyncio.create_subprocess_exec
    async def record(*args, **kwargs):
        child = await spawn(*args, **kwargs)
        processes.append(child)
        if ending == 'cancel_repeated':
            wait = child.wait
            async def delayed_wait():
                code = await wait()
                cleanup_started.set()
                await cleanup_release.wait()
                return code
            child.wait = delayed_wait
        return child
    monkeypatch.setattr(asyncio,'create_subprocess_exec',record)
    disconnected = asyncio.Event()
    initial = True
    async def receive():
        nonlocal initial
        if initial:
            initial = False
            return {'type':'http.request','body':b'','more_body':False}
        await disconnected.wait()
        return {'type':'http.disconnect'}
    messages = []
    async def send(message): messages.append(message)
    scope = {'type':'http','asgi':{'version':'3.0'},'http_version':'1.1','method':'GET',
             'scheme':'http','path':'/api/upgrade-prep/8','raw_path':b'/api/upgrade-prep/8',
             'query_string':b'','root_path':'','headers':[(b'authorization',headers['Authorization'].encode())],
             'client':('127.0.0.1',12345),'server':('testserver',80)}
    work = asyncio.create_task(client.app(scope,receive,send))
    try:
        async def started():
            while not installed_engine['requests']:
                await asyncio.sleep(.005)
        await asyncio.wait_for(started(),1.5)
        if ending == 'disconnect':
            disconnected.set()
            await asyncio.wait_for(work,1)
            assert any(m.get('status')==499 for m in messages)
        else:
            work.cancel()
            if ending == 'cancel_repeated':
                await asyncio.wait_for(cleanup_started.wait(),1)
                work.cancel()
                await asyncio.sleep(.01)
                assert not work.done()
                free = upgrade_prep._READ_SLOT.acquire(blocking=False)
                if free: upgrade_prep._READ_SLOT.release()
                assert not free
                cleanup_release.set()
            with pytest.raises(asyncio.CancelledError): await work
        assert len(processes)==1 and processes[0].returncode is not None
        assert upgrade_prep._READ_SLOT.acquire(blocking=False)
        upgrade_prep._READ_SLOT.release()
        assert not any(b'calls_idle' in m.get('body',b'') for m in messages)
    finally:
        cleanup_release.set()
        installed_engine['hold'].set()
        if not work.done():
            work.cancel()
            await upgrade_prep._finish(work)


@pytest.mark.parametrize('binding', ['root','database','users'])
def test_changed_server_selection_does_not_release_previous_observations(site, monkeypatch, binding):
    import auth
    import settings
    from services import upgrade_prep
    client, _, _, headers, root = site
    async def collect(*args, **kwargs):
        if binding == 'root': monkeypatch.setattr(settings,'PROJECT_ROOT',str(root/'changed'))
        elif binding == 'users': monkeypatch.setattr(auth,'USERS_PATH',str(root/'changed-users.json'))
        else: monkeypatch.setenv('AGENTS_DB_PATH',str(root/'changed.db'))
        return {'observations':{'active_calls':{'state':'pass','reason':'calls_idle',
                 'checked_at':'2026-11-27T00:00:00Z','reachable':True,'counts':{'active_calls':0}}},
                'engine_identity':{'example-private':'not-public'}}
    monkeypatch.setattr(upgrade_prep,'read_installed_preparation_observations',collect)
    response = client.get('/api/upgrade-prep/8',headers=headers)
    assert response.status_code == 200
    current = [item for item in response.json()['items'] if item['id'] in {'accounts','config_agents','active_calls'}]
    assert all(item['reason']=='input_changed' and 'counts' not in item for item in current)


def test_expired_session_is_denied_before_collection(site):
    import auth
    from datetime import timedelta
    client, _, calls, _, _ = site
    token = auth.create_access_token({'sub':'legacy-operator'},expires_delta=timedelta(seconds=-1))
    assert client.get('/api/upgrade-prep/8',headers={'Authorization':'Bearer '+token}).status_code == 401
    assert calls == []


@pytest.mark.parametrize('value', [None, ''])
def test_database_selection_preserves_actual_missing_vs_empty_default(site, monkeypatch, value):
    from agents_store import DB_DEFAULT
    client, _, calls, headers, _ = site
    if value is None: monkeypatch.delenv('AGENTS_DB_PATH')
    else: monkeypatch.setenv('AGENTS_DB_PATH',value)
    assert client.get('/api/upgrade-prep/8',headers=headers).status_code == 200
    assert calls[0][0][1] == (DB_DEFAULT if value is None else '')


@pytest.mark.asyncio
async def test_slow_body_is_bounded_before_any_collection(site):
    import asyncio
    import time
    import httpx
    client, _, calls, headers, _ = site
    ended = []
    async def body():
        try:
            await asyncio.sleep(5)
            yield b'example-private-request'
        finally: ended.append(True)
    started = time.monotonic()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=client.app),base_url='http://test') as web:
        response = await web.request('GET','/api/upgrade-prep/8',headers=headers,content=body())
    assert response.status_code == 422 and time.monotonic()-started < .8
    assert calls == [] and ended == [True]
    assert 'example-private-request' not in response.text


@pytest.mark.parametrize('path', ['/api/upgrade-prep/8/record','/api/upgrade-prep/8/backups','/api/upgrade-prep/8/backup-preview'])
def test_no_action_route_is_exposed(site,path):
    client, _, calls, headers, _ = site
    assert client.post(path,headers=headers,json={}).status_code == 404
    assert calls == []


@pytest.mark.asyncio
async def test_actual_route_and_owned_child_project_only_partial_public_facts(site, installed_engine, monkeypatch):
    import auth
    import settings
    import hashlib
    from datetime import datetime, timezone
    import httpx
    from services import upgrade_prep
    client, source, _, headers, _ = site
    installed_engine['source'].write_bytes(source.read_bytes())
    monkeypatch.setattr(auth,'USERS_PATH',str(installed_engine['source']))
    monkeypatch.setattr(settings,'PROJECT_ROOT',str(installed_engine['root']))
    monkeypatch.setenv('AGENTS_DB_PATH',str(installed_engine['database']))
    monkeypatch.setattr(upgrade_prep,'read_installed_preparation_observations',REAL_COLLECT)
    monkeypatch.setattr(upgrade_prep,'installed_engine_profile',lambda:installed_engine['profile'])
    files = [installed_engine['source'],installed_engine['database'],installed_engine['root']/'config/ai-agent.yaml']
    before = {p:hashlib.sha256(p.read_bytes()).hexdigest() for p in files}
    started = datetime.now(timezone.utc).replace(microsecond=0)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=client.app),base_url='http://test') as web:
        response = await web.get('/api/upgrade-prep/8',headers=headers)
    assert response.status_code == 200 and response.headers['cache-control']=='no-store'
    value = response.json()
    observed = {item['id']:item for item in value['items']}
    assert observed['accounts']['reason']=='accounts_readable'
    assert observed['config_agents']['reason']=='config_agents_compatible'
    assert observed['active_calls']['counts']=={'active_calls':0}
    stamp = datetime.strptime(observed['active_calls']['checked_at'],'%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)
    assert started <= stamp <= datetime.now(timezone.utc)
    assert value['can_record'] is False and value['can_upgrade'] is False
    assert all(observed[name]['state']=='not_checked' for name in ('server','ownership','backup','target'))
    assert len(installed_engine['requests']) == 1
    assert 'example-health-token' not in response.text
    assert 'example-private-call' not in response.text and 'engine_identity' not in response.text
    assert str(installed_engine['root']) not in response.text
    assert before == {p:hashlib.sha256(p.read_bytes()).hexdigest() for p in files}
