"""Selected local engine and bounded advisory reads, without application startup."""
import json

import pytest

from tests.test_upgrade_prep_collection import STAMP


def test_stats_zero_is_only_a_scoped_observation():
    from services.upgrade_prep_engine import parse_stats
    result = parse_stats(200, json.dumps({'active_calls': 0, 'active_playbacks': 0,
                                         'provider_sessions': 0, 'sessions': []}).encode(), STAMP)
    assert result == {'state': 'pass', 'reason': 'calls_idle', 'checked_at': STAMP,
                      'reachable': True, 'counts': {'active_calls': 0}}


@pytest.mark.parametrize('status,count', [(403, 0), (500, 0), (200, True), (200, -1)])
def test_stats_never_turns_error_or_wrong_count_types_into_idle(status, count):
    from services.upgrade_prep_engine import parse_stats
    result = parse_stats(status, json.dumps({'active_calls': count, 'active_playbacks': 0,
                                           'provider_sessions': 0, 'sessions': []}).encode(), STAMP)
    assert result['reason'] == 'calls_unavailable' and 'counts' not in result


@pytest.mark.asyncio
async def test_installed_observation_entrypoint_is_explicit_and_preserves_old_callers(tmp_path):
    from services import upgrade_prep
    result = await upgrade_prep.read_installed_preparation_observations(
        tmp_path, tmp_path/'agents.db', tmp_path/'config/users.json',
        engine_profile=None, checked_at=STAMP)
    assert set(result) == {'observations', 'engine_identity'}
    assert result['observations']['active_calls']['reason'] == 'calls_unavailable'

import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import socketserver
import tempfile
import threading
from urllib.parse import urlsplit

from tests.test_upgrade_prep_collection import project
from tests.test_upgrade_prep_account_generation import users_source


@pytest.fixture
def installed(tmp_path):
    from services.upgrade_prep import READ_BUDGET_SECONDS
    database=project(tmp_path);source=users_source(tmp_path)
    (tmp_path/'.env').write_text('HEALTH_API_TOKEN=example-health-token\n')
    (tmp_path/'docker-compose.yml').write_text('services: {}\n')
    state={'count':0,'status':200,'body':None,'requests':[],'docker_gets':[],
           'mutate':None,'hold':None,'metadata_hook':None}
    class Health(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_GET(self):
            state['requests'].append((self.path,self.headers.get('Authorization')))
            if state['hold'] is not None:state['hold'].wait(READ_BUDGET_SECONDS+1)
            if state['mutate'] is not None:state['mutate']()
            body=state['body']
            if body is None:
                body=json.dumps({'active_calls':state['count'],'active_playbacks':0,'provider_sessions':0,
                                 'sessions':[{'call_id':'example-private-call'}]*state['count']}).encode()
            self.send_response(state['status'])
            if state['status']==302:self.send_header('Location','http://example.invalid/private')
            self.end_headers()
            try:self.wfile.write(body)
            except (BrokenPipeError,ConnectionResetError):pass
    health=ThreadingHTTPServer(('127.0.0.1',0),Health);health.daemon_threads=True
    thread=threading.Thread(target=lambda:health.serve_forever(poll_interval=.01),daemon=True);thread.start()
    prefix='com.docker.compose.';host='/installed/project';admin='a'*64;engine='b'*64
    labels={prefix+'project':'example',prefix+'project.working_dir':host,
            prefix+'project.config_files':host+'/docker-compose.yml'}
    def row(cid,service):
        return {'Id':cid,'Image':'sha256:'+'c'*64,'State':{'Running':True,'Pid':10,'StartedAt':'2026-11-27T00:00:00Z'},
                'RestartCount':0,'HostConfig':{'NetworkMode':'host'},
                'Config':{'Hostname':cid[:12],'Labels':{**labels,prefix+'service':service},
                          'Env':['HEALTH_BIND_HOST=0.0.0.0','HEALTH_BIND_PORT='+str(health.server_port)]},
                'Mounts':[{'Type':'bind','Source':host,'Destination':str(tmp_path),'RW':True}] if service=='admin_ui' else
                         [{'Type':'bind','Source':host+'/config','Destination':'/app/config','RW':True}]}
    state['admin']=row(admin,'admin_ui');state['engine']=row(engine,'ai_engine')
    class Docker(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_GET(self):
            state['docker_gets'].append(self.path)
            if state.get('metadata_status'):
                self.send_response(state['metadata_status']);self.end_headers();self.wfile.write(b'{}');return
            if state['metadata_hook'] is not None:state['metadata_hook'](self.path)
            path=urlsplit(self.path).path
            if path=='/info':value={'ID':'example-daemon','OSType':'linux','OperatingSystem':'Debian'}
            elif path=='/containers/json':
                value=[{'Id':state[x]['Id'],'Labels':dict(state[x]['Config']['Labels']),
                        'ImageID':state[x]['Image'],'State':'running' if state[x]['State']['Running'] else 'exited'} for x in ('admin','engine')]
                state['list_count']=state.get('list_count',0)+1
                if state.get('list_hook'):state['list_hook'](value,state['list_count'])
            elif path in ('/containers/'+admin[:12]+'/json','/containers/'+admin+'/json'):value=state['admin']
            elif path=='/containers/'+engine+'/json':value=state['engine']
            else:self.send_error(404);return
            self.send_response(200);self.end_headers();self.wfile.write(json.dumps(value).encode())
    class Unix(socketserver.ThreadingMixIn,socketserver.UnixStreamServer):daemon_threads=True
    with tempfile.TemporaryDirectory(prefix='t3e-',dir='/tmp') as socketdir:
        sock=Path(socketdir)/'docker.sock';docker=Unix(str(sock),Docker)
        docker_thread=threading.Thread(target=lambda:docker.serve_forever(poll_interval=.01),daemon=True);docker_thread.start()
        state.update({'root':tmp_path,'database':database,'source':source,'profile':{
            'schema_version':1,'kind':'engine_profile','profile':'admin_container_hostnet_v1',
            'docker_endpoint':'unix://'+str(sock),'self_container_hint':admin[:12],
            'custom_health_url_configured':False}})
        try:yield state
        finally:
            if state['hold'] is not None:state['hold'].set()
            docker.shutdown();docker.server_close();docker_thread.join(1)
            health.shutdown();health.server_close();thread.join(1)


async def installed_read(state):
    from services import upgrade_prep
    return await upgrade_prep.read_installed_preparation_observations(
        state['root'],state['database'],state['source'],engine_profile=state['profile'],checked_at=STAMP)


@pytest.mark.asyncio
async def test_real_unix_selection_loopback_single_get_and_canonical_projection(installed):
    from services import upgrade_prep
    result=await installed_read(installed)
    assert result['engine_identity']['source_state']=='observed'
    assert result['observations']['active_calls']['reason']=='calls_idle'
    assert installed['requests']==[('/sessions/stats','Bearer example-health-token')]
    report=upgrade_prep._canonical().build_report(result['observations'])
    calls=next(row for row in report['items'] if row['id']=='active_calls')
    assert calls['state']=='pass' and calls['counts']=={'active_calls':0}
    assert not report['can_record'] and not report['can_upgrade']
    assert next(row for row in report['items'] if row['id']=='server')['state']=='not_checked'
    assert 'example-health-token' not in json.dumps(result)
    assert 'example-private-call' not in json.dumps(result)
    assert set(row['id'] for row in report['items'])==set(upgrade_prep._canonical().ITEM_IDS)


@pytest.mark.asyncio
@pytest.mark.parametrize('kind',['stopped','network','remote','custom_url','mismatch','duplicate_engine'])
async def test_unqualified_profile_never_sends_token_or_health_get(installed,kind):
    prefix='com.docker.compose.'
    if kind=='stopped':installed['engine']['State']['Running']=False
    elif kind=='network':installed['engine']['HostConfig']['NetworkMode']='bridge'
    elif kind=='remote':installed['profile']['docker_endpoint']='tcp://example.invalid:2375'
    elif kind=='custom_url':installed['profile']['custom_health_url_configured']=True
    elif kind=='mismatch':installed['engine']['Config']['Labels'][prefix+'project']='foreign'
    else:installed['admin']['Config']['Labels'][prefix+'service']='ai_engine'
    result=await installed_read(installed)
    assert result['observations']['active_calls']['reason']=='calls_unavailable'
    assert not installed['requests']


@pytest.mark.asyncio
@pytest.mark.parametrize('count',[0,2])
async def test_positive_calls_count_never_exposes_private_sessions(installed,count):
    installed['count']=count
    result=await installed_read(installed)
    assert result['observations']['active_calls']['counts']=={'active_calls':count}
    assert result['observations']['active_calls']['reason']==('calls_idle' if count==0 else 'calls_active')
    assert 'example-private-call' not in json.dumps(result)


@pytest.mark.asyncio
@pytest.mark.parametrize('kind',['forbidden','server_error','redirect','truncated','oversized','boolean','missing','error_zero'])
async def test_real_http_failures_do_not_blank_other_qualified_sections(installed,kind):
    if kind in ('forbidden','server_error','redirect'):installed['status']={'forbidden':403,'server_error':500,'redirect':302}[kind]
    elif kind=='truncated':installed['body']=b'{'
    elif kind=='oversized':installed['body']=b' '*65537
    else:
        body={'active_calls':False if kind=='boolean' else 0,'active_playbacks':0,'provider_sessions':0,'sessions':[]}
        if kind=='missing':body.pop('active_calls')
        if kind=='error_zero':body['error']='example-private-error'
        installed['body']=json.dumps(body).encode()
    result=await installed_read(installed)
    assert result['observations']['active_calls']['reason']=='calls_unavailable'
    assert 'counts' not in result['observations']['active_calls']
    assert result['observations']['accounts']['reason']=='accounts_readable'
    assert result['observations']['config_agents']['reason']=='config_agents_compatible'
    assert len(installed['requests'])==1


@pytest.mark.asyncio
@pytest.mark.parametrize('kind',['source','container','token'])
async def test_real_request_generation_change_invalidates_common_observations(installed,monkeypatch,kind):
    def mutate():
        if kind=='source':installed['source'].write_text('{}')
        elif kind=='container':installed['engine']['RestartCount']+=1
        else:monkeypatch.setenv('HEALTH_API_TOKEN','example-changed-token')
    installed['mutate']=mutate
    result=await installed_read(installed)
    if kind=='container':
        assert result['observations']['accounts']['reason']=='accounts_readable'
        assert result['observations']['config_agents']['reason']=='config_agents_compatible'
        assert result['observations']['active_calls']['reason']=='input_changed'
    else:
        assert all(row['reason']=='input_changed' for row in result['observations'].values())
    assert result['engine_identity']['source_state']=='changed'


@pytest.mark.asyncio
async def test_private_process_token_is_separate_and_never_child_environment(installed,monkeypatch):
    from services import upgrade_prep
    monkeypatch.setenv('HEALTH_API_TOKEN','example-process-token')
    spawn=asyncio.create_subprocess_exec;children=[]
    async def track(*args,**kwargs):
        assert 'example-process-token' not in repr(args)+repr(kwargs.get('env'))
        child=await spawn(*args,**kwargs);children.append(child);return child
    monkeypatch.setattr(upgrade_prep.asyncio,'create_subprocess_exec',track)
    result=await installed_read(installed)
    assert installed['requests']==[('/sessions/stats','Bearer example-process-token')]
    assert 'example-process-token' not in json.dumps(result)
    assert children[0].returncode==0


@pytest.mark.asyncio
async def test_blocked_health_cancellation_reaps_child_and_releases_shared_slot(installed,monkeypatch):
    from services import upgrade_prep
    installed['hold']=threading.Event();children=[];spawn=asyncio.create_subprocess_exec
    async def track(*args,**kwargs):
        child=await spawn(*args,**kwargs);children.append(child);return child
    monkeypatch.setattr(upgrade_prep.asyncio,'create_subprocess_exec',track)
    task=asyncio.create_task(installed_read(installed))
    for _ in range(100):
        if installed['requests']:break
        await asyncio.sleep(.01)
    assert installed['requests']
    task.cancel()
    with pytest.raises(asyncio.CancelledError):await task
    assert children[0].returncode is not None
    assert upgrade_prep._READ_SLOT.acquire(blocking=False)
    upgrade_prep._READ_SLOT.release()

import ast
from functools import lru_cache
from types import SimpleNamespace
import yaml


@lru_cache(maxsize=1)
def actual_health_code():
    root=Path(__file__).resolve().parents[1]
    tree=ast.parse((root/'src/engine.py').read_text())
    node=next(n for n in ast.walk(tree) if isinstance(n,ast.AsyncFunctionDef) and n.name=='_start_health_server')
    return compile(ast.fix_missing_locations(ast.Module(body=[node],type_ignores=[])),'actual_engine_health','exec')


@lru_cache(maxsize=1)
def actual_merge():
    root=Path(__file__).resolve().parents[1]
    node=next(n for n in ast.parse((root/'src/config/loaders.py').read_text()).body
              if isinstance(n,ast.FunctionDef) and n.name=='deep_merge_dicts')
    namespace={};exec(compile(ast.fix_missing_locations(ast.Module(body=[node],type_ignores=[])),'actual_native_merge','exec'),namespace)
    return namespace['deep_merge_dicts']


async def actual_engine_listener(health):
    captured=[]
    startup_errors=[]
    class Router:
        def add_get(self,*args):pass
        def add_post(self,*args):pass
    class Runner:
        def __init__(self,*args):pass
        async def setup(self):pass
    class Site:
        def __init__(self,runner,host,port):captured.append((host,port))
        async def start(self):pass
    class Engine:
        config=SimpleNamespace(health=SimpleNamespace(**health))
        def __getattr__(self,name):return lambda *args:None
    import os
    namespace={'__name__':'src.engine','__package__':'src','os':os,'web':SimpleNamespace(Application=lambda:SimpleNamespace(router=Router(),on_shutdown=[]),AppRunner=Runner,TCPSite=Site),
               'logger':SimpleNamespace(info=lambda *args,**kw:None,error=lambda *args,**kw:startup_errors.append((args,kw)))}
    exec(actual_health_code(),namespace);await namespace['_start_health_server'](Engine())
    assert not startup_errors, startup_errors
    return captured[0]


@pytest.mark.asyncio
@pytest.mark.parametrize('base,local,env,expected',[
    ({},{},{},15000),
    ({'health':{'port':18000,'host':'0.0.0.0'}},{},{},18000),
    ({'health':{'port':18000}},{'health':{'port':19000}},{},19000),
    ({'health':{'port':18000}},{'health':{'port':None}},{},15000),
    ({'health':{'port':18000}},{'health':None},{},15000),
    ({'health':{'port':18000}},{},{'HEALTH_BIND_PORT':' 20000 ','HEALTH_BIND_HOST':'127.0.0.1'},20000),
    ({'health':{'port':18000}},{},{'HEALTH_BIND_PORT':'','HEALTH_BIND_HOST':'0.0.0.0'},None),
    ({},{},{'HEALTH_BIND_PORT':'abc','HEALTH_BIND_HOST':'0.0.0.0'},None),
    ({},{},{'HEALTH_BIND_PORT':'0','HEALTH_BIND_HOST':'0.0.0.0'},None),
    ({},{},{'HEALTH_BIND_HOST':''},None),
])
async def test_actual_engine_method_and_native_yaml_merge_listener_parity(tmp_path,monkeypatch,base,local,env,expected):
    from services.upgrade_prep_collection import _Sources
    from services.upgrade_prep_engine import listener,Unavailable
    (tmp_path/'config').mkdir();(tmp_path/'config/ai-agent.yaml').write_text(yaml.safe_dump(base))
    (tmp_path/'config/ai-agent.local.yaml').write_text(yaml.safe_dump(local))
    for key in ('HEALTH_BIND_HOST','HEALTH_BIND_PORT'):monkeypatch.delenv(key,raising=False)
    for key,value in env.items():monkeypatch.setenv(key,value)
    merged=actual_merge()(base,local)
    actual_host,actual_port=await actual_engine_listener(merged.get('health',{}))
    sources=_Sources(tmp_path)
    try:
        if expected is None:
            with pytest.raises(Unavailable):listener(sources,[key+'='+value for key,value in env.items()])
        else:
            assert listener(sources,[key+'='+value for key,value in env.items()])==actual_port==expected
            assert actual_host in ('127.0.0.1','0.0.0.0')
        sources.check()
    finally:sources.close()


def test_listener_parses_each_configuration_file_once_and_still_refuses_duplicates(tmp_path,monkeypatch):
    from services import yaml_syntax
    from services.upgrade_prep_collection import _Sources
    from services.upgrade_prep_engine import listener,Unavailable
    (tmp_path/'config').mkdir();(tmp_path/'config/ai-agent.yaml').write_text('health:\n  port: 18000\n')
    (tmp_path/'config/ai-agent.local.yaml').write_text('')
    constructed=[]
    for name in ('CSafeLoader','SafeLoader'):
        original=getattr(yaml,name,None)
        if original is None:continue
        class Counting(original):
            def __init__(self,stream):constructed.append(name);super().__init__(stream)
        monkeypatch.setattr(yaml,name,Counting)
    def second_parse(text):raise AssertionError('listener parsed a file twice')
    monkeypatch.setattr(yaml_syntax,'_safe_load_no_duplicates',second_parse)
    sources=_Sources(tmp_path)
    try:
        assert listener(sources,['HEALTH_BIND_HOST=0.0.0.0'])==18000
        assert len(constructed)==2
    finally:sources.close()
    duplicate=tmp_path/'duplicate';(duplicate/'config').mkdir(parents=True)
    (duplicate/'config/ai-agent.yaml').write_text('health:\n  port: 18000\nhealth:\n  port: 19000\n')
    sources=_Sources(duplicate)
    try:
        with pytest.raises(Unavailable):listener(sources,['HEALTH_BIND_HOST=0.0.0.0'])
    finally:sources.close()


@pytest.mark.asyncio
async def test_explicit_runtime_listener_override_does_not_fake_valid_configuration(installed):
    (installed['root']/'config/ai-agent.yaml').write_text('providers: [')
    result=await installed_read(installed)
    assert result['observations']['active_calls']['reason']=='calls_idle'
    assert result['observations']['config_agents']['reason']!='config_agents_compatible'


@pytest.mark.asyncio
async def test_unproved_yaml_expansion_is_unknown_when_runtime_port_is_absent(installed):
    installed['engine']['Config']['Env']=['HEALTH_BIND_HOST=0.0.0.0']
    (installed['root']/'config/ai-agent.yaml').write_text('providers: {fixture: {type: local}}\nother: "${UNPROVED}"\n')
    result=await installed_read(installed)
    assert result['observations']['active_calls']['reason']=='calls_unavailable' and not installed['requests']


@pytest.mark.asyncio
@pytest.mark.parametrize('kind',['root_mode','parent_mode','environment_type'])
async def test_unqualified_source_permissions_and_runtime_env_shape_never_send_token(installed,kind):
    if kind=='root_mode':installed['root'].chmod(0o777)
    elif kind=='parent_mode':
        directory=installed['root']/'operator';directory.mkdir();directory.chmod(0o777)
        (directory/'compose.yml').write_text('services: {}\n')
        for service in ('admin','engine'):
            installed[service]['Config']['Labels']['com.docker.compose.project.config_files']='/installed/project/operator/compose.yml'
    else:installed['engine']['Config']['Env'].append(True)
    result=await installed_read(installed)
    assert result['observations']['active_calls']['reason']=='calls_unavailable'
    assert not installed['requests']

@pytest.mark.parametrize('field,value',[
    ('DOCKER_HOST','tcp://example.invalid:2375'),('DOCKER_CONTEXT','remote'),
    ('DOCKER_TLS_VERIFY','1'),('DOCKER_CERT_PATH','/example'),
])
def test_trusted_profile_derivation_never_interprets_remote_or_tls_selectors(monkeypatch,field,value):
    from services import upgrade_prep
    monkeypatch.setattr(upgrade_prep.sys,'platform','linux')
    monkeypatch.setattr(upgrade_prep.socket,'gethostname',lambda:'a'*12)
    for name in ('DOCKER_HOST','DOCKER_CONTEXT','DOCKER_TLS_VERIFY','DOCKER_CERT_PATH'):monkeypatch.delenv(name,raising=False)
    monkeypatch.setenv(field,value)
    assert upgrade_prep.installed_engine_profile() is None


def test_trusted_profile_uses_kernel_hint_not_overridable_hostname(monkeypatch):
    from services import upgrade_prep
    monkeypatch.setattr(upgrade_prep.sys,'platform','linux')
    monkeypatch.setattr(upgrade_prep.socket,'gethostname',lambda:'a'*12)
    for name in ('DOCKER_HOST','DOCKER_CONTEXT','DOCKER_TLS_VERIFY','DOCKER_CERT_PATH','AI_ENGINE_HEALTH_URL'):monkeypatch.delenv(name,raising=False)
    monkeypatch.setenv('HOSTNAME','untrusted-global-name')
    profile=upgrade_prep.installed_engine_profile()
    assert profile['self_container_hint']=='a'*12
    assert profile['docker_endpoint']=='unix:///var/run/docker.sock'
    assert not profile['custom_health_url_configured']


@pytest.mark.asyncio
async def test_lost_final_metadata_read_is_unknown_not_a_claimed_source_change(installed):
    installed['mutate']=lambda:installed.update(metadata_status=503)
    result=await installed_read(installed)
    assert result['observations']['active_calls']['reason']=='calls_unavailable'
    assert 'counts' not in result['observations']['active_calls']
    assert result['observations']['accounts']['reason']=='accounts_readable'
    assert result['observations']['config_agents']['reason']=='config_agents_compatible'


@pytest.mark.parametrize('patch', [
    {'active_playbacks': True}, {'provider_sessions': 0.0},
    {'sessions': {}}, {'sessions': [{}]}, {'active_calls': 0.0},
])
def test_stats_rejects_contradictory_or_non_integer_companion_values(patch):
    from services.upgrade_prep_engine import parse_stats
    value = {'active_calls': 0, 'active_playbacks': 0, 'provider_sessions': 0, 'sessions': []}
    value.update(patch)
    result = parse_stats(200, json.dumps(value).encode(), STAMP)
    assert result['reason'] == 'calls_unavailable' and 'counts' not in result


@pytest.mark.asyncio
async def test_blocked_health_read_expires_whole_budget_and_releases_admission(installed):
    from services import upgrade_prep
    import time
    installed['hold'] = threading.Event()
    started = time.monotonic()
    result = await upgrade_prep.read_installed_preparation_observations(
        installed['root'], installed['database'], installed['source'],
        engine_profile=installed['profile'], checked_at=STAMP)
    assert time.monotonic() - started < upgrade_prep.READ_BUDGET_SECONDS + .8
    assert result['observations']['active_calls']['reason'] == 'calls_unavailable'
    assert 'counts' not in result['observations']['active_calls']
    installed['hold'].set()
    installed['hold'] = None
    following = await upgrade_prep.read_installed_preparation_observations(
        installed['root'], installed['database'], installed['source'],
        engine_profile=installed['profile'], checked_at=STAMP)
    assert following['observations']['active_calls']['reason'] == 'calls_idle'


@pytest.mark.parametrize('process,file_value,expected', [
    (None, 'example-file-token', 'example-file-token'),
    ('', 'example-file-token', 'example-file-token'),
    ('   ', 'example-file-token', ''),
    ('example-process-token', 'example-file-token', 'example-process-token'),
    (None, '', ''),
])
def test_private_token_source_precedence_and_trim(tmp_path, process, file_value, expected):
    from services.upgrade_prep_collection import _Sources
    from services.upgrade_prep_engine import _token
    (tmp_path/'.env').write_text('HEALTH_API_TOKEN='+file_value+'\n')
    sources = _Sources(tmp_path)
    try:
        assert _token(sources, process) == expected
    finally:
        sources.close()


@pytest.mark.parametrize('token', ['example\r\nprivate', 'é', 'x'*4097])
def test_unqualified_private_token_never_enters_http(tmp_path, token):
    from services.upgrade_prep_collection import _Sources
    from services.upgrade_prep_engine import _token, Unavailable
    sources = _Sources(tmp_path)
    try:
        with pytest.raises(Unavailable):
            _token(sources, token)
    finally:
        sources.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('replacement', ['missing', 'directory'])
async def test_final_previously_witnessed_database_unavailable_discards_call_count(installed, replacement):
    # A normal data subdirectory is not a configuration source directory.
    # This reaches the DB family bracket independently of root-directory drift.
    data = installed['root']/'data'
    data.mkdir()
    database = data/'agents.db'
    installed['database'].rename(database)
    installed['database'] = database
    def mutate():
        installed['database'].unlink()
        if replacement == 'directory':
            installed['database'].mkdir()
    installed['mutate'] = mutate
    result = await installed_read(installed)
    assert result['observations']['active_calls']['reason'] == 'calls_unavailable'
    assert 'counts' not in result['observations']['active_calls']
    assert result['engine_identity'] == {'schema_version': 1, 'source_state': 'unavailable'}
    assert result['observations']['accounts']['reason'] == 'accounts_unavailable'
    assert result['observations']['config_agents']['reason'] == 'config_inputs_unavailable'
    assert len(installed['requests']) == 1


def _host_mount(container='a'*64, mount_id=35):
    return f'{mount_id} 20 8:1 /docker/containers/{container}/hostname /etc/hostname rw,relatime - ext4 /dev/sda rw\n'.encode()


@pytest.mark.parametrize('raw',[b'', _host_mount()+_host_mount(), _host_mount().replace(b'/hostname ',b'/other '),
                                _host_mount().replace(b'a'*64,b'a'*12), b'x'*(2*1024*1024+1)])
def test_host_identity_witness_refuses_missing_ambiguous_wrong_or_oversized(raw):
    from services.upgrade_prep_engine import hostname_mount_witness, Unavailable
    with pytest.raises(Unavailable):hostname_mount_witness(raw)


def test_host_hostname_profile_uses_full_kernel_mount_identity(monkeypatch):
    from services import upgrade_prep, upgrade_prep_engine as engine
    monkeypatch.setattr(upgrade_prep.sys,'platform','linux')
    monkeypatch.setattr(upgrade_prep.socket,'gethostname',lambda:'native-pbx-host')
    for name in ('DOCKER_HOST','DOCKER_CONTEXT','DOCKER_TLS_VERIFY','DOCKER_CERT_PATH','AI_ENGINE_HEALTH_URL'):
        monkeypatch.delenv(name,raising=False)
    expected=engine.hostname_mount_witness(_host_mount())
    monkeypatch.setattr(engine,'hostname_mount_witness',lambda:expected)
    profile=upgrade_prep.installed_engine_profile()
    assert profile['self_container_hint']=='a'*64
    assert profile['self_mount_witness']==expected
    def missing():raise engine.Unavailable
    monkeypatch.setattr(engine,'hostname_mount_witness',missing)
    assert upgrade_prep.installed_engine_profile() is None


@pytest.mark.parametrize('fault',[None,'wrong_hostname_path','wrong_container','replaced_mount','missing_mount'])
def test_host_self_witness_keeps_docker_and_final_bracket(installed,monkeypatch,fault):
    import time
    from services import upgrade_prep_engine as engine
    from services.upgrade_prep_collection import _Sources
    witness=engine.hostname_mount_witness(_host_mount())
    replaced=engine.hostname_mount_witness(_host_mount(mount_id=36))
    live=[witness]
    def sample():
        if live[0] is None:raise engine.Unavailable
        return live[0]
    monkeypatch.setattr(engine,'hostname_mount_witness',sample)
    installed['admin']['Config']['Hostname']='native-pbx-host'
    # Filesystem prefix differs legitimately from the mountinfo root.
    installed['admin']['HostnamePath']='/var/lib/docker/containers/'+'a'*64+'/hostname'
    if fault=='wrong_hostname_path':installed['admin']['HostnamePath']='/var/lib/docker/containers/'+'c'*64+'/hostname'
    if fault=='wrong_container':installed['admin']['Id']='c'*64
    profile={**installed['profile'],'self_container_hint':'a'*64,'self_mount_witness':witness,
             'deadline_monotonic_ns':time.monotonic_ns()+2_000_000_000}
    sources=_Sources(installed['root'])
    try:
        if fault in ('wrong_hostname_path','wrong_container'):
            with pytest.raises(engine.Unavailable):engine.Observer(sources,profile)
            assert not installed['requests']
        else:
            observer=engine.Observer(sources,profile)
            assert observer.calls(None,STAMP)['reason']=='calls_idle'
            if fault=='replaced_mount':live[0]=replaced
            if fault=='missing_mount':live[0]=None
            if fault:
                with pytest.raises((engine.Changed,engine.Unavailable)):observer.check()
            else:observer.check()
    finally:sources.close()


def test_host_mount_witness_ignores_unrelated_unicode_mount_and_accepts_unicode_storage_prefix():
    import hashlib
    from services.upgrade_prep_engine import hostname_mount_witness
    unrelated='40 20 8:1 /home/José/app /app/project rw - ext4 /dev/sda rw\n'.encode()
    expected=hostname_mount_witness(_host_mount())
    assert hostname_mount_witness(_host_mount()+unrelated)==expected
    unicode_root=_host_mount().replace(b'/docker/', '/données/'.encode())
    observed=hostname_mount_witness(unicode_root+unrelated)
    assert observed['container_id']=='a'*64
    assert observed['sha256']==hashlib.sha256(unicode_root.rstrip(b'\n')).hexdigest()


@pytest.mark.asyncio
async def test_list_status_age_drift_does_not_change_authoritative_selection(installed):
    def drift(rows,count):
        for row in rows:
            row['Status']='Up '+str(count)+' seconds'
            row['Names']=['/display-name-'+str(count)]
    installed['list_hook']=drift
    result=await installed_read(installed)
    assert result['observations']['active_calls']['reason']=='calls_idle'
    assert result['engine_identity']['source_state']=='observed'


@pytest.mark.asyncio
@pytest.mark.parametrize('field',['Id','Labels','ImageID','State'])
async def test_list_authoritative_changes_across_queries_still_refuse(installed,field):
    def drift(rows,count):
        if count%2==0:
            if field=='Labels':rows[0]['Labels']['com.docker.compose.service']='foreign'
            elif field=='Id':rows[1]['Id']='d'*64
            else:rows[0][field]='foreign'
    installed['list_hook']=drift
    result=await installed_read(installed)
    assert result['observations']['active_calls']['reason']!='calls_idle'
    assert not installed['requests']


@pytest.mark.asyncio
@pytest.mark.parametrize('field',['Pid','StartedAt','Image','RestartCount'])
async def test_real_inspected_engine_changes_remain_guarded(installed,field):
    def mutate():
        if field=='Pid':installed['engine']['State']['Pid']+=1
        elif field=='StartedAt':installed['engine']['State']['StartedAt']='2026-12-04T00:00:00Z'
        elif field=='Image':installed['engine']['Image']='sha256:'+'d'*64
        else:installed['engine']['RestartCount']+=1
    installed['mutate']=mutate
    result=await installed_read(installed)
    assert result['observations']['active_calls']['reason']=='input_changed'
    assert result['engine_identity']['source_state']=='changed'


@pytest.mark.asyncio
@pytest.mark.parametrize('field',['Labels','ImageID','State'])
async def test_engine_only_change_preserves_independent_sources_and_clears_binding(installed,field):
    def drift(rows,count):
        if count%2==0:
            if field=='Labels':rows[1]['Labels']['com.docker.compose.service']='foreign'
            else:rows[1][field]='foreign'
    installed['list_hook']=drift
    from services import upgrade_prep
    result=await upgrade_prep.read_installed_preparation_observations(
        installed['root'],installed['database'],installed['source'],engine_profile=installed['profile'],
        checked_at=STAMP,source_commit='a'*40,tool_identity={})
    assert result['observations']['accounts']['reason']=='accounts_readable'
    assert result['observations']['config_agents']['reason']=='config_agents_compatible'
    assert result['observations']['active_calls']['reason']=='input_changed'
    assert result['engine_identity']['source_state']=='changed'
    assert result['receipt_binding'] is None
    assert result['backup']['state']=='not_verified'


@pytest.mark.asyncio
@pytest.mark.parametrize('engine_value,shell_value,file_value,credential,expected',[
    ('engine-private-value',None,'','PRIVATE_TEST_KEY','config_agents_compatible'),
    (None,'admin-private-value','','PRIVATE_TEST_KEY','config_credentials_missing'),
    (None,None,'PRIVATE_TEST_KEY=file-private-value\n','PRIVATE_TEST_KEY','config_agents_compatible'),
])
async def test_installed_configuration_uses_selected_engine_credentials(installed,monkeypatch,engine_value,shell_value,file_value,credential,expected):
    if shell_value is None:monkeypatch.delenv('PRIVATE_TEST_KEY',raising=False)
    else:monkeypatch.setenv('PRIVATE_TEST_KEY',shell_value)
    if engine_value is not None:installed['engine']['Config']['Env'].append('PRIVATE_TEST_KEY='+engine_value)
    (installed['root']/'.env').write_text('HEALTH_API_TOKEN=example-health-token\n'+file_value)
    (installed['root']/'config/ai-agent.yaml').write_text('providers:\n  fixture:\n    type: openai_realtime\n    api_key_env: '+credential+'\n')
    result=await installed_read(installed)
    assert result['observations']['config_agents']['reason']==expected
    assert 'private-value' not in json.dumps(result)


@pytest.mark.asyncio
@pytest.mark.parametrize('fault',['unavailable','changed','environment_changed','duplicate'])
async def test_installed_configuration_engine_authority_fails_closed(installed,fault):
    installed['engine']['Config']['Env'].append('PRIVATE_TEST_KEY=engine-private-value')
    (installed['root']/'config/ai-agent.yaml').write_text('providers:\n  fixture:\n    type: openai_realtime\n    api_key_env: PRIVATE_TEST_KEY\n')
    if fault=='unavailable':installed['metadata_status']=500
    elif fault=='changed':installed['mutate']=lambda:installed['engine'].__setitem__('RestartCount',1)
    elif fault=='environment_changed':installed['mutate']=lambda:installed['engine']['Config']['Env'].append('UNRELATED=value')
    else:installed['engine']['Config']['Env'].append('PRIVATE_TEST_KEY=conflicting-private-value')
    result=await installed_read(installed)
    assert result['observations']['config_agents']['reason']==('input_changed' if fault in ('changed','environment_changed') else 'config_credentials_unavailable' if fault=='duplicate' else 'config_inputs_unavailable')


from tests.test_upgrade_prep_config_gate import CASES as CONFIG_GATE_CASES


@pytest.mark.asyncio
@pytest.mark.parametrize('name,blocks,process,dotenv',CONFIG_GATE_CASES,ids=[case[0] for case in CONFIG_GATE_CASES])
async def test_real_admin_collector_and_cli_report_same_shapes(installed,name,blocks,process,dotenv):
    from tests.test_upgrade_prep_config_gate import inputs,roster,report
    text='providers:\n  '+blocks
    (installed['root']/'config/ai-agent.yaml').write_text(text)
    (installed['root']/'.env').write_text('HEALTH_API_TOKEN=example-health-token\n'+''.join(key+'=synthetic-value\n' for key,value in dotenv.items() if value))
    installed['engine']['Config']['Env'].extend(key+'=synthetic-value' for key,value in process.items() if value)
    cli=report.assess_configuration(inputs(text,process,dotenv),roster(),checked_at=STAMP)
    actual=(await installed_read(installed))['observations']['config_agents']
    assert (actual['state'],actual['reason'])==(cli['state'],cli['reason'])
    assert actual['reason']=='config_agents_compatible'


@pytest.mark.asyncio
@pytest.mark.parametrize('routed',[False,True])
async def test_duplicate_engine_credential_is_local_to_its_block(installed,routed):
    text=('providers:\n  fixture: {type: local}\n  unused_tts: {type: cambai, enabled: false, api_key: "${UNUSED_KEY}"}\n'
          if not routed else 'providers:\n  fixture: {type: deepgram, api_key_env: UNUSED_KEY}\n')
    (installed['root']/'config/ai-agent.yaml').write_text(text)
    installed['engine']['Config']['Env'].extend(['UNUSED_KEY=first-private-value','UNUSED_KEY=second-private-value'])
    result=await installed_read(installed)
    observed=result['observations']['config_agents']
    assert observed['reason']==('config_credentials_unavailable' if routed else 'config_agents_compatible')
    assert 'private-value' not in json.dumps(result)


@pytest.mark.asyncio
@pytest.mark.parametrize('unused',[False,True])
@pytest.mark.parametrize('fault',['missing','changed'])
async def test_engine_independent_config_survives_engine_loss(installed,unused,fault):
    text='providers:\n  fixture: {type: local}\n'
    if unused:text+='  unused_tts: {type: cambai, enabled: false, api_key: "${UNUSED_KEY}"}\n'
    (installed['root']/'config/ai-agent.yaml').write_text(text)
    if fault=='missing':installed['profile']={}
    else:installed['mutate']=lambda:installed['engine'].__setitem__('RestartCount',1)
    result=await installed_read(installed)
    assert result['observations']['config_agents']['reason']=='config_agents_compatible'
    assert result['observations']['accounts']['reason']=='accounts_readable'
    assert result['engine_identity']['source_state']==('unavailable' if fault=='missing' else 'changed')
    assert result['observations']['active_calls']['reason']==('calls_unavailable' if fault=='missing' else 'input_changed')


@pytest.mark.asyncio
@pytest.mark.parametrize('name,host,key,env,expected',[
    ('fixture_llm','api.groq.com','${GROQ_API_KEY}',{'OPENAI_API_KEY':True},'config_credentials_missing'),
    ('deepseek_llm','api.deepseek.com','${DEEPSEEK_API_KEY}',{'OPENAI_API_KEY':True},'config_credentials_missing'),
    ('native_llm','127.0.0.1:8080','not-needed',{},'config_agents_compatible'),
    ('fixture_llm','api.openai.com','discarded',{'OPENAI_API_KEY':True},'config_agents_compatible'),
])
async def test_real_admin_collector_host_gate_matches_cli(installed,name,host,key,env,expected):
    import sqlite3
    import yaml
    from tests.test_upgrade_prep_config_gate import inputs,roster,report
    text=yaml.safe_dump({'providers':{name:{'type':'openai','chat_base_url':'https://'+host+'/v1','api_key':key},'local':{'type':'local'}},
                         'pipelines':{'fixture':{'stt':'local_stt','llm':name,'tts':'local_tts'}}})
    (installed['root']/'config/ai-agent.yaml').write_text(text)
    connection=sqlite3.connect(installed['database'])
    connection.execute("UPDATE agents SET provider='', extra_json=?",(json.dumps({'pipeline':'fixture'}),))
    connection.commit();connection.close()
    installed['engine']['Config']['Env'].extend(name+'=synthetic-key' for name in env)
    actual=(await installed_read(installed))['observations']['config_agents']
    cli=report.assess_configuration(inputs(text,env,route=roster(None,'fixture')),roster(None,'fixture'),checked_at=STAMP)
    assert actual['reason']==cli['reason']==expected


@pytest.mark.asyncio
@pytest.mark.parametrize('expected',['config_agents_compatible','agents_missing','legacy_import_pending','config_invalid','config_route_unresolved'])
@pytest.mark.parametrize('fault',['missing','changed','environment_changed'])
async def test_static_configuration_outcomes_do_not_require_engine_authority(installed,expected,fault):
    import sqlite3
    text='providers: {fixture: {type: local}}\n'
    connection=sqlite3.connect(installed['database'])
    if expected in ('agents_missing','legacy_import_pending'):connection.execute('DELETE FROM agents')
    if expected=='legacy_import_pending':
        connection.execute('DELETE FROM schema_migrations')
        text+='contexts: {legacy: {provider: fixture}}\n'
    elif expected=='config_invalid':connection.execute('UPDATE agents SET is_default=0')
    elif expected=='config_route_unresolved':connection.execute("UPDATE agents SET provider='missing'")
    connection.commit();connection.close()
    (installed['root']/'config/ai-agent.yaml').write_text(text)
    if fault=='missing':installed['profile']={}
    elif fault=='changed':installed['mutate']=lambda:installed['engine'].__setitem__('RestartCount',1)
    else:installed['mutate']=lambda:installed['engine']['Config']['Env'].append('UNRELATED=changed')
    actual=(await installed_read(installed))['observations']['config_agents']
    assert actual['reason']==expected
