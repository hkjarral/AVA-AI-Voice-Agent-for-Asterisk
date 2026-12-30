"""Trusted preparation GET uses real legacy sessions and no request facts."""
import importlib
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from fastapi import HTTPException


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
    # Mixed root/Admin collection may prepend the engine repository path.
    # This fixture exercises the backend application explicitly.
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    main = importlib.import_module('main')
    calls = []
    from services import upgrade_prep_gate as gate, update_preflight
    from api import system
    monkeypatch.setattr(system, '_current_project_head_sha', lambda: 'a' * 40)
    monkeypatch.setattr(system, '_project_host_root_from_admin_ui_container', lambda: str(tmp_path))
    monkeypatch.setattr(gate, 'prerequisite_versions', lambda *a: dict(source_version='7.7.7',cli_version=None,docker_version=None,compose_version=None))
    monkeypatch.setattr(update_preflight, 'preview', lambda *a, **kw: (_ for _ in ()).throw(HTTPException(409,'synthetic unobserved server')))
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


@pytest.mark.parametrize('kind,status', [('anonymous',401),('invalid',401),('removed',401),('disabled',401),('rotation',403)])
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
    assert set(value) == {'schema_version','checked_at','generation','target','items','backup','can_record','can_upgrade','record','resource_preflight'}
    assert value['schema_version'] == 2
    assert value['can_record'] is False and value['can_upgrade'] is False
    assert len(value['items']) == 7
    assert value['target'] == {'state':'unknown','ref':None,'commit':None,'reason':'target_unavailable'}
    assert value['record'] == {'id':None,'expires_at':None,'state':'absent'}
    assert 'must-never-escape' not in response.text and 'engine_identity' not in response.text
    assert len(calls) == 1
    args, kwargs = calls[0]
    assert tuple(map(Path,args)) == (root,root/'data/agents.db',source)
    assert kwargs == {'engine_profile':{'example':'server-derived'},'source_commit':'a'*40,'tool_identity':None}


@pytest.mark.parametrize('url,body', [('/api/upgrade-prep/8?root=/example',None),('/api/upgrade-prep/8?checked_at=2020',None),('/api/upgrade-prep/8',b'{}'),('/api/upgrade-prep/8',b'x'*70000)])
def test_request_cannot_supply_preparation_inputs(site,url,body):
    client, _, calls, headers, _ = site
    assert client.request('GET',url,headers=headers,content=body).status_code == 422
    assert calls == []


from services.upgrade_prep import read_installed_preparation_observations as REAL_COLLECT
# Root preparation fixtures are shared with CLI qualification. Append their
# package root without changing backend-first application imports in Admin CI.
import sys
_repository_root = str(Path(__file__).resolve().parents[3])
if _repository_root not in sys.path:
    sys.path.append(_repository_root)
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
    assert response.status_code == 409
    assert response.json()['detail'] == 'Something changed since this check. Check again.'
    assert 'counts' not in response.text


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


@pytest.mark.parametrize('path', ['/api/upgrade-prep/8/backups','/api/upgrade-prep/8/backup-preview'])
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
    assert all(observed[name]['state']=='not_observed' for name in ('server','ownership','backup','target'))
    assert len(installed_engine['requests']) == 1
    assert 'example-health-token' not in response.text
    assert 'example-private-call' not in response.text and 'engine_identity' not in response.text
    assert str(installed_engine['root']) not in response.text
    assert before == {p:hashlib.sha256(p.read_bytes()).hexdigest() for p in files}


def test_authenticated_selection_is_server_owned_and_mode_bound(site):
    from services import upgrade_prep_gate as gate
    client, _, calls, headers, root = site
    body={'schema_version':1,'mode':'main','ref':'main'}
    response=client.put('/api/upgrade-prep/8/selection',headers=headers,json=body)
    assert response.status_code==200
    assert response.headers['cache-control']=='no-store'
    assert gate.load_selection(root)==body
    old=gate.selection_digest(body)
    body['mode']='advanced'
    assert client.put('/api/upgrade-prep/8/selection',headers=headers,json=body).status_code==200
    assert gate.selection_digest(gate.load_selection(root))!=old
    assert calls==[]


@pytest.mark.parametrize('path', ['/api/upgrade-prep/8/selection','/api/upgrade-prep/8/record'])
def test_new_write_routes_require_real_legacy_session_before_lock_or_write(site,path):
    client, _, calls, _, root=site
    response=client.request('PUT' if path.endswith('selection') else 'POST',path,json={})
    assert response.status_code==401
    assert not (root/'.agent').exists()
    assert not (root/'data').exists()
    assert calls==[]


def test_record_request_refuses_oversize_duplicate_unknown_keys_without_record(site):
    client, _, _, headers, root=site
    base='{"schema_version":1,"generation":"'+'a'*64+'","own_backup_acknowledged":false,"request_id":"'+'b'*32+'"}'
    for body in (base[:-1]+',"generation":"'+'c'*64+'"}',base[:-1]+',"target":"main"}', 'x'*16385):
        response=client.post('/api/upgrade-prep/8/record',headers=headers,content=body)
        assert response.status_code==422
    assert not (root/'data/upgrade-prep').exists()


@pytest.fixture
def ready_installation(site, installed_engine, monkeypatch):
    """Real sources/collector/report/record/job code; synthetic Docker/OS/Git observations."""
    import asyncio
    import time
    from unittest.mock import Mock, AsyncMock
    from services import upgrade_prep, upgrade_prep_gate as gate, upgrade_prep_collection as collection
    from services import upgrade_prep_receipt as receipt, upgrade_prep_engine as engine, update_preflight
    from services.upgrade_prep_presence import binding_fact
    from api import system
    import auth
    import settings
    client, source, _, headers, _ = site
    root = installed_engine['root']
    import subprocess
    subprocess.run(['git','init','-q',str(root)],check=True)
    subprocess.run(['git','-C',str(root),'add','config/ai-agent.yaml','docker-compose.yml','.env'],check=True)
    (root/'data').mkdir(exist_ok=True)
    installed_engine['source'].write_bytes(source.read_bytes())
    monkeypatch.setattr(auth,'USERS_PATH',str(installed_engine['source']))
    monkeypatch.setattr(settings,'PROJECT_ROOT',str(root))
    monkeypatch.setenv('PROJECT_ROOT',str(root))
    monkeypatch.setenv('AGENTS_DB_PATH',str(installed_engine['database']))
    monkeypatch.setattr(upgrade_prep,'installed_engine_profile',lambda:installed_engine['profile'])
    state={'source':'a'*40,'target':'b'*40,'checks':[]}
    monkeypatch.setattr(gate,'source_version',lambda root,commit:'8.0.0' if commit=='b'*40 else '7.7.7')
    helper=dict(image_id='sha256:'+'f'*64,cli_version='7.7.7',source_commit='a'*40)
    monkeypatch.setattr(gate,'source_helper',lambda *a:helper.copy())
    monkeypatch.setattr(system,'_current_project_head_sha',lambda:state['source'])
    monkeypatch.setattr(system,'_project_host_root_from_admin_ui_container',lambda:'/installed/project')
    monkeypatch.setattr(system,'_docker_sock_host_path_from_admin_ui_container',lambda:'/synthetic.sock')
    monkeypatch.setattr(system,'_resolve_update_ref_sha',lambda ref:state['target'])
    evidence=json.dumps(dict(schema_version=1,target_version='8.0.0',min_source_version='7.7.7',
        account_migration=dict(state='not_included',note_id='account_migration_not_included'),
        cli_min_version='7.7.7',docker_min='23.0.0',compose_min='2.20.0',notes=['account_migration_not_included'])).encode()
    monkeypatch.setattr(gate,'read_tree_file',lambda root,commit,path,maximum:b'app=FastAPI(version="8.0.0")' if path=='admin_ui/backend/main.py' else evidence)
    monkeypatch.setattr(gate,'has_8_tag',lambda root:True)
    monkeypatch.setattr(gate,'prerequisite_versions',lambda *a:dict(source_version='7.7.7',cli_version='7.7.7',docker_version='24.0.0',compose_version='2.20.0',_helper=helper.copy()))
    closure=gate.canonical('receipt_binding')
    tool=dict(release='v7.7.7',commit='a'*40,modules_sha256={name:'c'*64 for name in closure.TOOL_FILES})
    monkeypatch.setattr(gate,'tool_identity',lambda:tool)
    original_get=engine.Observer._get
    def docker_get(observer,path):
        rows=original_get(observer,path)
        if path.startswith('/containers/json'):
            for row in rows:
                row.update(ImageID='sha256:'+'c'*64,State='running')
                row['Labels']['com.docker.compose.oneoff']='False'
        elif path.endswith('/json'):
            rows['Config']['Labels']['com.docker.compose.oneoff']='False'
        return rows
    monkeypatch.setattr(engine.Observer,'_get',docker_get)
    async def collect(root,database,users,*,engine_profile,source_commit=None,tool_identity=None,**kw):
        profile=dict(engine_profile,deadline_monotonic_ns=time.monotonic_ns()+1_900_000_000)
        with monkeypatch.context() as platform:
            platform.setattr(receipt.os if hasattr(receipt,'os') else __import__('os'),'geteuid',lambda:1000)
            platform.setattr(__import__('os'),'getegid',lambda:1000)
            def uid_mapping(name):
                if state.get('receipt_mapping') == 'unavailable':
                    raise OSError('synthetic unqualified receipt UID mapping')
                return '0 0 4294967295\n'
            platform.setattr(receipt,'_proc_map',uid_mapping)
            return collection._collect_observations(root,database,lambda names:{name:binding_fact(None,defined=False) for name in names},
                checked_at=gate.now(),configured_source=users,engine_profile=profile,request_health=lambda:None,
                receipt_context=dict(source_commit=source_commit,tool_identity=tool_identity))
    monkeypatch.setattr(upgrade_prep,'read_installed_preparation_observations',collect)
    def capacity(*args,**kw):state['checks'].append(args);return {}
    monkeypatch.setattr(update_preflight,'check',capacity)
    monkeypatch.setattr(update_preflight,'preview',capacity)
    monkeypatch.setattr(system,'_run_updater_ephemeral',Mock(return_value=(0,json.dumps(dict(services_rebuild=['ai_engine'])))))
    monkeypatch.setattr(system,'_ensure_updater_image_for_ref',Mock(return_value='updater:synthetic'))
    monkeypatch.setattr(system,'_check_active_calls',AsyncMock(return_value={'active_calls':0,'reachable':True}))
    docker=Mock()
    docker.info.return_value={'ID':'example-daemon'}
    docker.containers.create.return_value=Mock()
    monkeypatch.setattr(system.docker,'from_env',lambda **kw:docker)
    state.update(client=client,headers=headers,root=root,docker=docker,engine=installed_engine)
    response=client.put('/api/upgrade-prep/8/selection',headers=headers,json={'schema_version':1,'mode':'main','ref':'main'})
    assert response.status_code==200,response.text
    return state


def _prepare(ready, *, own=False, request_id='1'*32):
    client,headers=ready['client'],ready['headers']
    response=client.get('/api/upgrade-prep/8',headers=headers)
    assert response.status_code==200,response.text
    report=response.json()
    assert report['can_record'],report
    body=dict(schema_version=1,generation=report['generation'],own_backup_acknowledged=own,request_id=request_id)
    response=client.post('/api/upgrade-prep/8/record',headers=headers,json=body)
    assert response.status_code==200,response.text
    return body,response.json()


@pytest.mark.parametrize('release',['8.0.0','8.0.1','8.0.2','8.0.3','8.0.4','8.0.5'])
def test_included_account_notice_is_projected_from_compatible_manifest(ready_installation, monkeypatch, release):
    from services import upgrade_prep_gate as gate
    evidence = json.dumps(dict(schema_version=1,target_version=release,min_source_version='7.7.7',
        account_migration=dict(state='included',note_id='account_migration_included'),
        cli_min_version='7.7.6',docker_min='23.0.0',compose_min='2.0.0',notes=[])).encode()
    monkeypatch.setattr(gate,'read_tree_file',lambda root,commit,path,maximum:
        ('app=FastAPI(version="'+release+'")').encode() if path=='admin_ui/backend/main.py' else evidence)
    ready=ready_installation
    response=ready['client'].get('/api/upgrade-prep/8',headers=ready['headers'])
    assert response.status_code==200,response.text
    result=response.json()
    target=next(item for item in result['items'] if item['id']=='target')
    assert target['state']=='pass' and result['can_record']
    assert 'account_migration_included' in target['actions']
    assert 'account_migration_not_included' not in target['actions']


@pytest.mark.parametrize('mode,ref', [('main','main'),('advanced','main'),('stable','v8.0.0'),('advanced','feature/next')])
def test_real_collection_record_and_exact_sha_launch_without_verified_backup(ready_installation,mode,ref):
    ready=ready_installation
    from api import system
    chosen=ready['client'].put('/api/upgrade-prep/8/selection',headers=ready['headers'],json={'schema_version':1,'mode':mode,'ref':ref})
    assert chosen.status_code==200,chosen.text
    body,record=_prepare(ready)
    report=ready['client'].get('/api/upgrade-prep/8',headers=ready['headers']).json()
    assert report['can_upgrade'] and report['backup']['state']=='not_verified'
    assert report['record']==record
    assert 'account_migration_not_included' in next(i for i in report['items'] if i['id']=='target')['actions']
    before=len(ready['checks'])
    response=ready['client'].post('/api/system/updates/run',headers=ready['headers'],json={'ref':ref})
    assert response.status_code==200,response.text
    job_id=response.json()['job_id']
    assert len(ready['checks'])>before
    env=ready['docker'].containers.create.call_args.kwargs['environment']
    assert env['AAVA_UPDATE_RESOLVED_SHA']=='b'*40
    assert env['AAVA_UPDATE_PREP_RECORD_ID']==record['id']
    assert env['AAVA_UPDATE_PREP_MODE']==mode
    assert env['AAVA_UPDATE_REF']==ref
    plan_env=system._run_updater_ephemeral.call_args.kwargs['env']
    assert plan_env['AAVA_UPDATE_REF']==ref and plan_env['AAVA_UPDATE_RESOLVED_SHA']=='b'*40
    job=json.loads((ready['root']/'.agent/updates/jobs'/f'{job_id}.json').read_text())
    assert job['prep_record_id']==record['id'] and job['backup_state']=='none'
    assert job['prep_mode']==mode
    assert job['source_commit']=='a'*40 and job['target_commit']=='b'*40
    system._ensure_updater_image_for_ref.assert_not_called()
    assert ready['docker'].containers.create.call_args.args[0]=='sha256:'+'f'*64
    assert system._run_updater_ephemeral.call_args.kwargs['prepared_image']=='sha256:'+'f'*64
    assert job['updater_image_id']=='sha256:'+'f'*64
    reply=ready['client'].post('/api/system/updates/run',headers=ready['headers'],json={'ref':ref})
    assert reply.status_code==200 and reply.json()['job_id']==job_id
    ready['docker'].containers.create.assert_called_once()


@pytest.mark.parametrize('change',['config','source','target','selection','calls','expired'])
def test_changes_after_preparation_refuse_before_image_or_job(ready_installation,monkeypatch,change):
    from services import upgrade_prep_gate as gate
    from api import system
    from datetime import datetime,timedelta,timezone
    ready=ready_installation
    _prepare(ready)
    if change=='config':
        path=ready['root']/'config/ai-agent.yaml';path.write_text(path.read_text()+'\n# changed since check\n')
    elif change=='source':ready['source']='d'*40
    elif change=='target':ready['target']='d'*40
    elif change=='selection':
        assert ready['client'].put('/api/upgrade-prep/8/selection',headers=ready['headers'],json={'schema_version':1,'mode':'advanced','ref':'main'}).status_code==200
    elif change=='calls':ready['engine']['count']=1
    else:
        future=(datetime.now(timezone.utc)+timedelta(seconds=901)).strftime('%Y-%m-%dT%H:%M:%SZ')
        monkeypatch.setattr(gate,'now',lambda:future)
    response=ready['client'].post('/api/system/updates/run',headers=ready['headers'],json={'ref':'main'})
    assert response.status_code==409,response.text
    if change=='calls':assert 'Wait for active calls' in response.text
    if change=='expired':assert 'This check has expired' in response.text
    system._ensure_updater_image_for_ref.assert_not_called()
    assert not (ready['root']/'.agent/updates/jobs').exists()
    ready['docker'].containers.create.assert_not_called()


def test_record_ack_replay_and_changed_body_are_durable(ready_installation):
    ready=ready_installation
    body,record=_prepare(ready,own=True)
    path=ready['root']/'data/upgrade-prep/8.0.json'
    before=path.read_bytes()
    reply=ready['client'].post('/api/upgrade-prep/8/record',headers=ready['headers'],json=body)
    assert reply.status_code==200 and reply.json()==record
    assert path.read_bytes()==before
    changed={**body,'own_backup_acknowledged':False}
    reply=ready['client'].post('/api/upgrade-prep/8/record',headers=ready['headers'],json=changed)
    assert reply.status_code==409
    assert path.read_bytes()==before
    current=ready['client'].get('/api/upgrade-prep/8',headers=ready['headers']).json()
    assert current['backup']['state']=='own_backup'


def test_lost_start_reply_reconciles_same_job_after_restart_expiry_and_migration(ready_installation,monkeypatch):
    from datetime import datetime,timedelta,timezone
    from services import upgrade_prep_gate as gate
    from api import system
    ready=ready_installation
    _prepare(ready)
    ready['docker'].containers.create.side_effect=RuntimeError('synthetic lost Docker create receipt')
    first=ready['client'].post('/api/system/updates/run',headers=ready['headers'],json={'ref':'main'})
    assert first.status_code==503,first.text
    files=list((ready['root']/'.agent/updates/jobs').glob('*.json'))
    assert len(files)==1
    job_id=files[0].stem
    # A fresh process can recover from disk, without the old request's memory.
    gate.canonical.cache_clear()
    ready['source']='b'*40
    ready['target']='d'*40
    future=(datetime.now(timezone.utc)+timedelta(seconds=901)).strftime('%Y-%m-%dT%H:%M:%SZ')
    monkeypatch.setattr(gate,'now',lambda:future)
    system._ensure_updater_image_for_ref.reset_mock()
    reply=ready['client'].post('/api/system/updates/run',headers=ready['headers'],json={'ref':'main'})
    assert reply.status_code==200 and reply.json()['job_id']==job_id
    ready['docker'].containers.create.assert_called_once()
    system._ensure_updater_image_for_ref.assert_not_called()
    changed=ready['client'].post('/api/system/updates/run',headers=ready['headers'],json={'ref':'main','include_ui':True})
    assert changed.status_code==409
    assert len(list(files[0].parent.glob('*.json')))==1


def test_record_and_selection_share_existing_control_lock_with_rollback(ready_installation):
    import fcntl
    ready=ready_installation
    body,_=_prepare(ready)
    path=ready['root']/'.agent/updates/control.lock'
    with path.open('rb') as owner:
        fcntl.flock(owner,fcntl.LOCK_EX|fcntl.LOCK_NB)
        record=ready['client'].post('/api/upgrade-prep/8/record',headers=ready['headers'],json={**body,'request_id':'2'*32})
        selection=ready['client'].put('/api/upgrade-prep/8/selection',headers=ready['headers'],json={'schema_version':1,'mode':'advanced','ref':'main'})
        update=ready['client'].post('/api/system/updates/run',headers=ready['headers'],json={'ref':'main'})
    assert record.status_code==selection.status_code==update.status_code==409
    assert not (ready['root']/'.agent/updates/jobs').exists()


@pytest.mark.parametrize('future_observation', [False, True])
def test_record_collection_crosses_clock_boundary_without_accepting_future_observations(ready_installation, monkeypatch, future_observation):
    from datetime import datetime, timedelta, timezone
    from services import upgrade_prep, upgrade_prep_gate as gate
    ready = ready_installation
    current = datetime(2026, 12, 3, tzinfo=timezone.utc)
    def clock():
        nonlocal current
        current += timedelta(seconds=1)
        return current.strftime('%Y-%m-%dT%H:%M:%SZ')
    monkeypatch.setattr(gate, 'now', clock)
    original = upgrade_prep.read_installed_preparation_observations
    async def collect(*args, **kwargs):
        result = await original(*args, **kwargs)
        if future_observation:
            result['observations']['accounts']['checked_at'] = '2026-12-04T00:00:00Z'
        return result
    monkeypatch.setattr(upgrade_prep, 'read_installed_preparation_observations', collect)
    report = ready['client'].get('/api/upgrade-prep/8', headers=ready['headers']).json()
    body = dict(schema_version=1, generation=report['generation'], own_backup_acknowledged=False, request_id='1'*32)
    response = ready['client'].post('/api/upgrade-prep/8/record', headers=ready['headers'], json=body)
    path = ready['root']/'data/upgrade-prep/8.0.json'
    if future_observation:
        assert response.status_code == 409, response.text
        assert not path.exists()
    else:
        assert response.status_code == 200, response.text
        value = json.loads(path.read_text())
        assert set(value['readiness']) == gate.canonical('record').ITEM_IDS
        assert all(observation['checked_at'] <= value['created_at']
                   for observation in value['readiness'].values())
        assert all(value['readiness'][name]['checked_at'] < value['created_at']
                   for name in ('accounts', 'config_agents', 'active_calls'))
        gate.canonical('record').validate_record(value, now=value['created_at'])
        created = datetime.strptime(value['created_at'], '%Y-%m-%dT%H:%M:%SZ')
        expires = datetime.strptime(value['expires_at'], '%Y-%m-%dT%H:%M:%SZ')
        assert (expires-created).total_seconds() == 900
        before = path.read_bytes()
        replay = ready['client'].post('/api/upgrade-prep/8/record', headers=ready['headers'], json=body)
        assert replay.status_code == 200 and replay.json() == response.json(), replay.text
        assert path.read_bytes() == before


def test_terminal_failure_requires_new_preparation_for_another_job(ready_installation):
    ready=ready_installation
    _prepare(ready)
    first=ready['client'].post('/api/system/updates/run',headers=ready['headers'],json={'ref':'main'})
    assert first.status_code==200,first.text
    path=ready['root']/'.agent/updates/jobs'/(first.json()['job_id']+'.json')
    job=json.loads(path.read_text());job.update(status='failed',finished_at='2026-12-03T00:00:00Z',exit_code=1)
    path.write_text(json.dumps(job))
    same=ready['client'].post('/api/system/updates/run',headers=ready['headers'],json={'ref':'main'})
    assert same.status_code==200 and same.json()==first.json()
    _prepare(ready,request_id='2'*32)
    new=ready['client'].post('/api/system/updates/run',headers=ready['headers'],json={'ref':'main'})
    assert new.status_code==200 and new.json()!=first.json(),new.text
    assert ready['docker'].containers.create.call_count==2


def test_verified_backup_acknowledgment_refusal_and_false_replay_write_once(ready_installation,monkeypatch):
    import os
    from services import upgrade_prep_receipt as receipt, upgrade_prep_gate as gate
    ready=ready_installation
    stamp=gate.now()
    proof=dict(receipt_id='9'*32,file_sha256='8'*64,file_identity=[1,2,1000,1000,0o100644,1024,10,10],
               completed_at=stamp,path='/operator-backups/verified',age_seconds=0,provenance='operator_trusted')
    monkeypatch.setattr(receipt.canonical(),'read_receipts',lambda *a,**kw:dict(state='verified',reason='verified',receipt=proof))
    report=ready['client'].get('/api/upgrade-prep/8',headers=ready['headers']).json()
    assert report['can_record'] and report['backup']['state']=='verified',report
    body=dict(schema_version=1,generation=report['generation'],own_backup_acknowledged=True,request_id='3'*32)
    refused=ready['client'].post('/api/upgrade-prep/8/record',headers=ready['headers'],json=body)
    assert refused.status_code==409 and refused.json()['detail']=='A verified backup is already recorded. Check again.'
    path=ready['root']/'data/upgrade-prep/8.0.json'
    assert not path.exists()
    body['own_backup_acknowledged']=False
    response=ready['client'].post('/api/upgrade-prep/8/record',headers=ready['headers'],json=body)
    assert response.status_code==200,response.text
    before=path.read_bytes()
    replay=ready['client'].post('/api/upgrade-prep/8/record',headers=ready['headers'],json=body)
    assert replay.status_code==200 and replay.json()==response.json()
    assert path.read_bytes()==before and path.stat().st_mode&0o777==0o600
    private=json.loads(before)
    assert private['backup']['receipt_id']==proof['receipt_id']
    assert proof['receipt_id'] not in json.dumps(report)


def test_changed_verified_backup_identity_requires_recheck_before_apply(ready_installation,monkeypatch):
    from services import upgrade_prep_receipt as receipt, upgrade_prep_gate as gate
    ready=ready_installation
    proof=dict(receipt_id='9'*32,file_sha256='8'*64,file_identity=[1,2,1000,1000,0o100644,1024,10,10],
               completed_at=gate.now(),path='/operator-backups/verified',age_seconds=0,provenance='operator_trusted')
    monkeypatch.setattr(receipt.canonical(),'read_receipts',lambda *a,**kw:dict(state='verified',reason='verified',receipt=proof))
    _prepare(ready)
    proof['file_sha256']='7'*64
    response=ready['client'].post('/api/system/updates/run',headers=ready['headers'],json={'ref':'main'})
    assert response.status_code==409,response.text
    ready['docker'].containers.create.assert_not_called()


def test_unavailable_receipt_mapping_keeps_independently_qualified_preparation(ready_installation):
    ready=ready_installation
    ready['receipt_mapping']='unavailable'
    _prepare(ready,own=True)
    response=ready['client'].get('/api/upgrade-prep/8',headers=ready['headers'])
    assert response.status_code==200,response.text
    report=response.json()
    assert report['can_record'] and report['can_upgrade']
    assert report['backup']['state']=='own_backup' and report['backup']['provenance']=='none'
    ownership=next(item for item in report['items'] if item['id']=='ownership')
    assert ownership['state']=='pass' and ownership['reason']=='ownership_matches'


def test_major_helper_is_pinned_across_source_tag_replacement(ready_installation,monkeypatch):
    from services import upgrade_prep_gate as gate
    from api import system
    ready=ready_installation
    _prepare(ready)
    original=gate.admit_update
    async def admitted(*args,**kwargs):
        value=await original(*args,**kwargs)
        monkeypatch.setattr(gate,'source_helper',lambda *a:dict(image_id='sha256:'+'d'*64,cli_version='7.7.7',source_commit='a'*40))
        return value
    monkeypatch.setattr(gate,'admit_update',admitted)
    response=ready['client'].post('/api/system/updates/run',headers=ready['headers'],json={'ref':'main'})
    assert response.status_code==200,response.text
    assert ready['docker'].containers.create.call_args.args[0]=='sha256:'+'f'*64
    assert system._run_updater_ephemeral.call_args.kwargs['prepared_image']=='sha256:'+'f'*64
    system._ensure_updater_image_for_ref.assert_not_called()


def test_missing_source_helper_keeps_exact_major_target_visible_without_fabricated_plan(ready_installation,monkeypatch):
    from services import upgrade_prep_gate as gate
    from api import system
    ready=ready_installation
    monkeypatch.setattr(gate,'source_helper',lambda *a:None)
    monkeypatch.setattr(gate,'prerequisite_versions',lambda *a:dict(source_version='7.7.7',cli_version=None,docker_version='24.0.0',compose_version='2.20.0',_helper=None))
    report=ready['client'].get('/api/upgrade-prep/8',headers=ready['headers']).json()
    assert not report['can_record'] and not report['can_upgrade']
    response=ready['client'].get('/api/system/updates/plan',headers=ready['headers'],params={'ref':'main'})
    assert response.status_code==200,response.text
    assert response.json()['plan']==dict(target_version='8.0.0',target_commit='b'*40,planning_status='unavailable',preparation_required=True,preparation_message='AVA 8.0 is not available yet.')
    system._run_updater_ephemeral.assert_not_called()
    system._ensure_updater_image_for_ref.assert_not_called()

@pytest.mark.parametrize('refused',[False,True])
def test_prepare_shows_installed_capacity_without_changing_refusal_authority(ready_installation,monkeypatch,refused):
    from services import update_preflight
    from test_upgrade_prep_capacity import measured
    ready=ready_installation
    seen=[]
    def capacity(*args,**kwargs):
        seen.append((args, kwargs))
        if refused:
            error=HTTPException(409,'Measured capacity insufficient')
            error.resource_preflight=measured()
            raise error
        return measured()
    monkeypatch.setattr(update_preflight,'preview',capacity)
    monkeypatch.setattr(update_preflight,'check',capacity)
    response=ready['client'].get('/api/upgrade-prep/8',headers=ready['headers'])
    assert response.status_code==200,response.text
    report=response.json()
    assert seen and seen[-1][0][1]==('installed',)
    assert seen[-1][1]==dict(source_commit=ready['source'], target_commit=ready['target'])
    assert report['resource_preflight']['capacity']['filesystems'][0]['mount_point']=='/srv/containerd'
    assert report['resource_preflight']['capacity']['filesystems'][0]['available_bytes']==1
    assert 'must-not-escape' not in json.dumps(report)
    server=next(row for row in report['items'] if row['id']=='server')
    assert server['state']==('not_observed' if refused else 'pass')
    if refused:
        assert not report['can_record'] and not report['can_upgrade']
        result=ready['client'].post('/api/upgrade-prep/8/record',headers=ready['headers'],json=dict(
            schema_version=1,generation=report['generation'],request_id='f'*32,own_backup_acknowledged=False))
        assert result.status_code==409
        assert not (ready['root']/'data/upgrade-prep/8.0.json').exists()


def test_real_engine_change_keeps_readable_items_but_refuses_record(ready_installation):
    ready = ready_installation
    engine = ready['engine']
    engine['mutate'] = lambda: engine['engine'].__setitem__('RestartCount', engine['engine']['RestartCount'] + 1)
    response = ready['client'].get('/api/upgrade-prep/8', headers=ready['headers'])
    assert response.status_code == 200, response.text
    report = response.json()
    items = {row['id']: row for row in report['items']}
    assert items['accounts']['state'] == 'pass'
    assert items['config_agents']['state'] == 'pass'
    assert items['active_calls']['reason'] == 'input_changed'
    assert not report['can_record'] and not report['can_upgrade']
    result = ready['client'].post('/api/upgrade-prep/8/record', headers=ready['headers'], json=dict(
        schema_version=1, generation=report['generation'], request_id='e'*32, own_backup_acknowledged=False))
    assert result.status_code == 409
    assert not (ready['root']/'data/upgrade-prep/8.0.json').exists()
    ready['docker'].containers.create.assert_not_called()


@pytest.mark.parametrize('old_status', ['failed', 'running'])
def test_distinct_maintenance_update_after_major_preparation_keeps_reservation_authority(ready_installation, monkeypatch, old_status):
    from services import upgrade_prep_gate as gate
    from api import system
    ready = ready_installation
    _prepare(ready)
    initial = ready['client'].post('/api/system/updates/run', headers=ready['headers'], json={'ref': 'main'})
    assert initial.status_code == 200, initial.text
    path = ready['root']/'.agent/updates/jobs'/(initial.json()['job_id']+'.json')
    job = json.loads(path.read_text())
    job['status'] = old_status
    path.write_text(json.dumps(job))
    original = gate.update_target
    async def maintenance_target(root, ref):
        target = await original(root, ref)
        return dict(target, version='7.7.7', readiness_raw=None)
    monkeypatch.setattr(gate, 'update_target', maintenance_target)
    reply = ready['client'].post('/api/system/updates/run', headers=ready['headers'], json={'ref': 'release/7.7'})
    if old_status == 'running':
        assert reply.status_code == 409 and 'already running' in reply.text, reply.text
    else:
        assert reply.status_code == 200, reply.text
        assert reply.json()['job_id'] != initial.json()['job_id']


@pytest.mark.parametrize('state', ['not_observed', 'attention', 'fail'])
def test_configuration_advisory_can_record_and_preserves_observation(ready_installation, monkeypatch, state):
    from services import upgrade_prep, upgrade_prep_gate as gate
    ready = ready_installation
    original = upgrade_prep.read_installed_preparation_observations
    async def collect(*args, **kwargs):
        value = await original(*args, **kwargs)
        reason = {'not_observed':'config_metadata_ambiguous', 'attention':'config_route_unresolved', 'fail':'config_invalid'}[state]
        value['observations']['config_agents'] = dict(state=state, reason=reason, checked_at=gate.now())
        return value
    monkeypatch.setattr(upgrade_prep, 'read_installed_preparation_observations', collect)
    response = ready['client'].get('/api/upgrade-prep/8', headers=ready['headers'])
    assert response.status_code == 200, response.text
    report = response.json()
    assert report['can_record'], report
    item = next(item for item in report['items'] if item['id']=='config_agents')
    assert item['state'] == state
    body = dict(schema_version=1, generation=report['generation'], own_backup_acknowledged=False, request_id='9'*32)
    recorded = ready['client'].post('/api/upgrade-prep/8/record', headers=ready['headers'], json=body)
    assert recorded.status_code == 200, recorded.text
    value = json.loads((ready['root']/'data/upgrade-prep/8.0.json').read_text())
    assert value['readiness']['config_agents']['state'] == state
