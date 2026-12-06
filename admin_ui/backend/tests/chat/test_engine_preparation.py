"""Signed outage requests probe the configured backup without a web prerequisite."""
from unittest.mock import AsyncMock
import json
import asyncio
import httpx

import pytest
import yaml

from .test_apply import people,signed,wire,acknowledge
from .test_engine_switch_delivery import configured
from .test_actions_model import model
from services import chat_engine_health as health

REAL_PROBE=health._probe


@pytest.mark.parametrize('kind',['deepgram','google_live','elevenlabs_agent','grok','openai_realtime'])
def test_signed_switch_prepares_with_normal_validation_without_prior_receipt(configured,signed,monkeypatch,kind):
    import settings
    from api import config
    store,person,_=configured
    path=settings.CONFIG_PATH
    document=yaml.safe_load(open(path).read())
    document['providers']['backup']={'type':kind,'enabled':True,'api_key':'synthetic-key',
        'agent_id':'synthetic-agent','model':'gpt-realtime'}
    open(path,'w').write(yaml.safe_dump(document))
    with store.transaction() as db: db.execute('DELETE FROM chat_engine_health')
    validation=AsyncMock(return_value={'status':'success','message':'Credentials verified'})
    monkeypatch.setattr(config,'_verify_provider_credentials',validation,raising=False)
    monkeypatch.setattr(health,'_probe',REAL_PROBE)
    import websockets
    class Socket:
        def __init__(self,*args,**kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self,*args): pass
        async def recv(self): return json.dumps({'type':'session.created','session':{'model':'gpt-realtime'}})
    monkeypatch.setattr(websockets,'connect',Socket)
    model(monkeypatch,{'name':'engine.switch','inputs':{'all_agents_on':'local'}})
    payload={**wire(person),'text':'Switch all agents on local to the configured backup.','want_receipt':True}
    response=signed('/internal/chat/message',payload).json()
    if response.get('kind')=='text' and 'stored' in response.get('text',''):
        acknowledge(signed,wire(person),response)
        response=signed('/internal/chat/message',payload).json()
    assert response.get('card',{}).get('kind')=='action_review',response
    assert 'backup' in str(response)
    if kind!='openai_realtime': validation.assert_awaited_once()


@pytest.mark.parametrize('fault',['failed','timeout','credential_changed'])
def test_signed_failed_or_changed_validation_never_offers_switch(configured,signed,monkeypatch,fault):
    from pathlib import Path
    import settings
    from api import config
    from agents_store import AgentsStore
    from fastapi import HTTPException
    _,person,_=configured
    path=Path(settings.CONFIG_PATH)
    document=yaml.safe_load(path.read_text())
    document['providers']['backup']={'type':'deepgram','api_key':'synthetic','enabled':True}
    path.write_text(yaml.safe_dump(document))
    async def validate(*args):
        if fault=='credential_changed': Path(settings.ENV_PATH).write_text('DEEPGRAM_API_KEY=changed-synthetic\n')
        if fault=='timeout': raise asyncio.TimeoutError()
        if fault=='failed': raise HTTPException(400,'Synthetic rejection')
        return {'status':'success'}
    monkeypatch.setattr(config,'_verify_provider_credentials',validate)
    monkeypatch.setattr(health,'_probe',REAL_PROBE)
    model(monkeypatch,{'name':'engine.switch','inputs':{'all_agents_on':'local'}})
    payload={**wire(person),'text':'Switch all agents on local to the configured backup.','want_receipt':True}
    response=signed('/internal/chat/message',payload).json()
    if response.get('kind')=='text' and 'stored' in response.get('text',''):
        acknowledge(signed,wire(person),response)
        response=signed('/internal/chat/message',payload).json()
    assert response['kind']=='text' and 'Deepgram' in response['text'],response
    with AgentsStore() as db: assert {row['provider'] for row in db.list_all()}=={'local'}


@pytest.mark.asyncio
@pytest.mark.parametrize('kind,field,url',[
    ('openai_realtime','base_url','wss://outside.invalid/v1/realtime'),
    ('deepgram','voice_agent_base_url','wss://outside.invalid/v1/agent/converse'),
    ('google_live','websocket_endpoint','wss://outside.invalid/ws'),
    ('grok','base_url','wss://outside.invalid/v1/realtime'),
    ('local','ws_url','ws://169.254.169.254:8765'),
])
async def test_no_validation_or_credentials_go_to_an_untrusted_target(monkeypatch,kind,field,url):
    from api import config
    check=AsyncMock(side_effect=AssertionError('must refuse before any validation I/O'))
    monkeypatch.setattr(config,'_verify_provider_credentials',check,raising=False)
    monkeypatch.setattr(config,'test_provider_connection',check)
    assert not await REAL_PROBE('backup',{'providers':{'backup':{'type':kind,field:url,'api_key':'synthetic'}}})
    check.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize('name,kind',[('deepgram','full'),('google_live','full'),('local_named_cloud','grok')])
async def test_canonical_alias_and_custom_instance_use_the_right_normal_validator(monkeypatch,name,kind):
    from api import config
    validation=AsyncMock(return_value={'status':'success'})
    monkeypatch.setattr(config,'_verify_provider_credentials',validation)
    assert await REAL_PROBE(name,{'providers':{name:{'type':kind,'api_key':'synthetic'}}})
    assert validation.await_args.args[0]==name
    assert validation.await_args.args[2]==(name if kind=='full' else kind)


@pytest.mark.asyncio
async def test_missing_explicit_key_source_does_not_validate_a_different_legacy_key(monkeypatch):
    from api import config
    monkeypatch.setenv('DEEPGRAM_API_KEY','wrong-fallback')
    validation=AsyncMock(return_value={'status':'success'})
    monkeypatch.setattr(config,'_verify_provider_credentials',validation)
    assert not await REAL_PROBE('backup',{'providers':{'backup':{'type':'deepgram','api_key_env':'ABSENT_SYNTHETIC_KEY'}}})
    validation.assert_not_called()


def test_preparation_budget_is_bounded_and_revokes_earlier_receipts(configured,monkeypatch):
    from services.chat_engine_switch import _config
    async def slow(*args): await asyncio.sleep(10)
    monkeypatch.setattr(health,'_probe',slow)
    monkeypatch.setattr(health,'PROBE_TIMEOUT',0.01)
    monkeypatch.setattr(health,'BATCH_TIMEOUT',0.02)
    assert health.prepare_checks(['backup'],_config())=={'backup':False}
    assert not health.serviceable('backup',_config())


def test_environment_referenced_credential_file_rotation_invalidates_evidence(configured,tmp_path,monkeypatch):
    from services.chat_engine_switch import _config_hash
    path=tmp_path/'key'
    path.write_text('synthetic-first')
    monkeypatch.setenv('SYNTHETIC_CREDENTIAL_PATH',str(path))
    cfg={'providers':{'backup':{'type':'grok','api_key_file':'${SYNTHETIC_CREDENTIAL_PATH}'}}}
    first=_config_hash(cfg)
    path.write_text('synthetic-rotated')
    assert _config_hash(cfg)!=first


@pytest.mark.asyncio
async def test_google_validation_uses_the_selected_api_mode_not_unused_uploaded_credentials(monkeypatch):
    from api import config
    validation=AsyncMock(return_value={'status':'success'})
    monkeypatch.setattr(config,'_verify_provider_credentials',validation)
    block={'type':'google_live','api_key':'synthetic','credentials_path':'unused-file','use_vertex_ai':False}
    assert await REAL_PROBE('backup',{'providers':{'backup':block}})
    assert 'credentials_path' not in validation.await_args.args[1]
    validation.reset_mock()
    assert not await REAL_PROBE('backup',{'providers':{'backup':{'type':'google_live','use_vertex_ai':True,'api_key':'not-used'}}})
    validation.assert_not_called()


@pytest.mark.asyncio
async def test_unused_credential_fields_do_not_probe_a_different_identity(monkeypatch):
    from api import config
    validation=AsyncMock(return_value={'status':'success'})
    monkeypatch.setattr(config,'_verify_provider_credentials',validation)
    assert await REAL_PROBE('backup',{'providers':{'backup':{
        'type':'grok','api_key':'synthetic','agent_id_file':'/does-not-exist'}}})
    assert 'agent_id_file' not in validation.await_args.args[1]


@pytest.mark.asyncio
@pytest.mark.parametrize('kind',['deepgram','google_live','elevenlabs_agent','grok','openai_realtime'])
async def test_normal_cloud_credential_redirect_is_not_positive_evidence(monkeypatch,kind):
    from services import checklist
    monkeypatch.setattr(checklist,'note_http_verification',AsyncMock())
    requests=[]
    def response(request):
        requests.append(request)
        return httpx.Response(302,headers={'Location':'https://outside.invalid/collect'})
    original=httpx.AsyncClient
    monkeypatch.setattr(httpx,'AsyncClient',lambda **kwargs:original(transport=httpx.MockTransport(response),**kwargs))
    block={'type':kind,'api_key':'synthetic','agent_id':'synthetic-agent','api_version':'beta'}
    assert not await REAL_PROBE('backup',{'providers':{'backup':block}})
    assert len(requests)==1 and requests[0].url.host!='outside.invalid'


@pytest.mark.asyncio
async def test_local_canonical_full_alias_checks_the_configured_server_models(monkeypatch,tmp_path):
    import settings,websockets
    monkeypatch.setattr(settings,'ENV_PATH',str(tmp_path/'.env'))
    monkeypatch.setenv('SYNTHETIC_LOCAL_URL','ws://127.0.0.1:7654')
    monkeypatch.delenv('LOCAL_WS_AUTH_TOKEN',raising=False)
    connections=[];sent=[]
    class Socket:
        def __init__(self,url,**kwargs): connections.append(url)
        async def __aenter__(self): return self
        async def __aexit__(self,*args): pass
        async def send(self,body): sent.append(json.loads(body))
        async def recv(self): return json.dumps({'type':'status_response','status':'ok','models':{
            role:{'loaded':True} for role in ('stt','llm','tts')}})
    monkeypatch.setattr(websockets,'connect',Socket)
    assert await REAL_PROBE('local',{'providers':{'local':{'type':'full','ws_url':'${SYNTHETIC_LOCAL_URL}'}}})
    assert connections==['ws://127.0.0.1:7654'] and sent==[{'type':'status'}]


def test_inventory_covers_every_routable_full_provider_kind():
    from src.config.provider_instances import FULL_AGENT_KINDS
    assert health.CLOUD_KINDS|{'local'}==FULL_AGENT_KINDS
    for kind in FULL_AGENT_KINDS:
        assert health.kind_for(kind,{'providers':{kind:{'type':'full'}}})==kind
    assert 'pipeline' in health.failure('backup',{'pipelines':{'backup':{}}})


def test_switch_probes_outside_writer_lock_and_rechecks_candidate(configured,monkeypatch):
    from contextlib import contextmanager
    from services import chat_engine_switch as switch,config_writers
    from services.chat_action_dispatch import Refuse
    _,person,_=configured
    locked=False
    real=config_writers.writer_lock
    @contextmanager
    def tracked(*args,**kwargs):
        nonlocal locked
        with real(*args,**kwargs):
            locked=True
            try: yield
            finally: locked=False
    monkeypatch.setattr(config_writers,'writer_lock',tracked)
    async def probe(*args):
        assert not locked
        return True
    monkeypatch.setattr(health,'_probe',probe)
    inputs=switch.prepare_switch(person,switch.SwitchInput(all_agents_on='local'))
    assert not isinstance(inputs,Refuse)
    async def changed(*args):
        assert not locked
        import settings
        from pathlib import Path
        Path(settings.ENV_PATH).write_text('ROTATED=yes\n')
        return True
    monkeypatch.setattr(health,'_probe',changed)
    assert isinstance(switch.prepare_switch(person,switch.SwitchInput(all_agents_on='local')),Refuse)


@pytest.mark.parametrize('kind,label',[('openai_realtime','OpenAI Realtime'),('deepgram','Deepgram'),('google_live','Google Live'),('elevenlabs_agent','ElevenLabs Agent'),('grok','xAI Grok Voice Agent')])
def test_failed_checks_use_provider_display_names(kind,label):
    message=health.failure('named',{'providers':{'named':{'type':kind}}})
    assert label in message
    assert f'the {kind} backup' not in message


def test_bound_review_receipt_survives_issuance_delay_but_not_failure_or_rotation(configured,monkeypatch):
    from services import chat_engine_switch as switch
    from services.chat_action_dispatch import Refuse
    _,person,_=configured
    now=health._now()
    monkeypatch.setattr(health,'_now',lambda:now)
    inputs=switch.prepare_switch(person,switch.SwitchInput(all_agents_on='local'))
    assert not isinstance(inputs,Refuse)
    # Issuance can be delayed after preparation. The generic signed intent
    # enforces its own600-second deadline; check its final valid second here.
    monkeypatch.setattr(health,'_now',lambda:now+720)
    assert switch.precheck(person,inputs) is None
    assert health.check('backup')['serviceable']
    assert switch.precheck(person,inputs) is None
    async def failed(*args): return False
    monkeypatch.setattr(health,'_probe',failed)
    assert not health.check('backup')['serviceable']
    assert isinstance(switch.precheck(person,inputs),Refuse)


def test_switch_back_probes_without_writer_lock_and_rechecks_revision(configured,monkeypatch):
    from services import chat_engine_switch as switch
    from services.revisions import RevisionStore
    from services.chat_action_dispatch import Refuse
    from agents_store import AgentsStore
    _,person,_=configured
    inputs=switch.prepare_switch(person,switch.SwitchInput(all_agents_on='local'))
    assert not isinstance(switch.execute(person,inputs),Refuse)
    rev=RevisionStore().last_committed('agent:desk').rev
    # A second process must be able to acquire the writer lock during I/O.
    import subprocess,sys
    # config paths are monkeypatched process-local, so use the actual lock path.
    from services.admin_state_migration import journal_path
    path=str(journal_path())
    async def probe(*args):
        completed=subprocess.run([sys.executable,'-c',
            'from services.config_writers import writer_lock;\nwith writer_lock('+repr(path)+'): pass'],capture_output=True,timeout=2)
        assert completed.returncode==0,completed.stderr
        return True
    monkeypatch.setattr(health,'_probe',probe)
    assert not isinstance(switch.prepare_back(person,switch.BackInput(revision=rev)),Refuse)
    async def edited(*args):
        with AgentsStore() as db: db.update('desk',voice='Changed')
        return True
    monkeypatch.setattr(health,'_probe',edited)
    assert isinstance(switch.prepare_back(person,switch.BackInput(revision=rev)),Refuse)
