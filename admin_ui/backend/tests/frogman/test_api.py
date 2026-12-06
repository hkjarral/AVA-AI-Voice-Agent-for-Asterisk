import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import AsyncMock

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from api import frogman as api
from services.principal import Principal, get_principal
from services.route_policy import enforce

ADMIN = Principal('user', 'synthetic', 'Synthetic admin', frozenset({'config.read', 'config.approve'}), True)


def app():
    value = FastAPI()
    value.include_router(api.router, prefix='/api/frogman', dependencies=[Depends(enforce)])
    return value


@pytest.mark.parametrize('kind,admin,grants,code', [
    ('user', True, {'config.read','config.approve'}, 200),
    ('user', False, {'config.read','config.approve'}, 403),
    ('user', True, {'config.read'}, 403),
    ('user', True, {'config.approve'}, 403),
    ('service', True, {'config.read','config.approve'}, 403),
    ('token', True, {'config.read','config.approve'}, 403),
])
def test_discovery_is_session_approval_admin_only(monkeypatch, kind, admin, grants, code):
    instance=app()
    instance.dependency_overrides[get_principal]=lambda:Principal(kind,'synthetic','Synthetic',frozenset(grants),admin)
    observe=AsyncMock(return_value={'state':'catalog_verified','catalog_tool_count':2})
    monkeypatch.setattr(api.connector,'discover',observe)
    monkeypatch.setattr(api,'_refresh',AsyncMock())
    with TestClient(instance) as client:
        result=client.post('/api/frogman/discover',json={})
    assert result.status_code==code
    assert observe.await_count == (1 if code==200 else 0)
    if code==200:assert result.headers['Cache-Control']=='no-store'


def test_no_generic_url_token_tool_or_parameters_in_request(monkeypatch):
    instance=app();instance.dependency_overrides[get_principal]=lambda:ADMIN
    observe=AsyncMock();monkeypatch.setattr(api.connector,'discover',observe)
    with TestClient(instance) as client:
        for body in [{'url':'https://secret.invalid/private'}, {'token':'private-input-control'}, {'tool':'fm_add_extension','params':{'confirm':True}}]:
            result=client.post('/api/frogman/discover',json=body)
            assert result.status_code==422
            assert 'private-input-control' not in result.text and 'https://secret.invalid/private' not in result.text
        assert client.post('/api/frogman/execute',json={}).status_code==404
    observe.assert_not_awaited()


def test_status_is_local_only_and_human_config_read(monkeypatch):
    instance=app();instance.dependency_overrides[get_principal]=lambda:ADMIN
    observe=AsyncMock();monkeypatch.setattr(api.connector,'discover',observe)
    monkeypatch.setattr(api.connector,'status',lambda:{'state':'disabled','token_set':False})
    with TestClient(instance) as client:
        result=client.get('/api/frogman/status')
    assert result.status_code==200 and result.json()['state']=='disabled'
    assert result.headers['Cache-Control']=='no-store'
    observe.assert_not_awaited()


@pytest.mark.parametrize('change',['disable','password','demote','unchanged','recovery'])
def test_real_session_is_rechecked_after_paused_read(tmp_path,monkeypatch,change):
    import auth
    from services.accounts import AccountStore

    monkeypatch.setenv('AAVA_ADMIN_STATE_DIR',str(tmp_path))
    monkeypatch.setattr(auth,'USERS_PATH',str(tmp_path/'users.json'))
    monkeypatch.setattr(auth,'SECRET_KEY','synthetic-frogman-session-key')
    auth.save_users({'admin':{'username':'admin','hashed_password':auth.get_password_hash('synthetic-recovery')}})
    store=AccountStore();person=store.create('SyntheticFrogmanAdmin','synthetic-password','admin')
    if change=='recovery':
        token=auth.create_access_token({'sub':'admin','pv':auth.recovery_password_version('admin',auth.get_user('admin').hashed_password)})
    else:
        token=auth.create_access_token({'sub':'u:'+person.id,'tv':person.token_version,'ag':person.session_generation})
    entered,release=threading.Event(),threading.Event()
    async def paused(*args,**kwargs):
        entered.set();assert await asyncio.to_thread(release.wait,3)
        return {'state':'catalog_verified','catalog_tool_count':257}
    monkeypatch.setattr(api.connector,'discover',paused)
    with TestClient(app()) as client,ThreadPoolExecutor(max_workers=1) as pool:
        pending=pool.submit(client.post,'/api/frogman/discover',json={},headers={'Authorization':'Bearer '+token})
        assert entered.wait(3)
        try:
            if change=='disable':store.set_disabled(person.id,True)
            elif change=='password':store.set_password(person.id,'replacement-password')
            elif change=='demote':store.update(person.id,role='viewer')
        finally:release.set()
        result=pending.result(timeout=5)
    if change in {'disable','password','demote'}:
        assert result.status_code in {401,403}
        assert 'catalog_tool_count' not in result.text
    else:assert result.status_code==200 and result.json()['catalog_tool_count']==257


def test_real_authenticated_private_settings_save_and_origin_rotation(tmp_path, monkeypatch):
    import auth
    from services.accounts import AccountStore
    from services import frogman_settings
    monkeypatch.setenv('AAVA_ADMIN_STATE_DIR',str(tmp_path))
    monkeypatch.setattr(auth,'USERS_PATH',str(tmp_path/'users.json'))
    monkeypatch.setattr(auth,'SECRET_KEY','synthetic-frogman-write-session-key')
    auth.save_users({})
    store=AccountStore();person=store.create('SyntheticConnectionAdmin','synthetic-password','admin')
    token=auth.create_access_token({'sub':'u:'+person.id,'tv':person.token_version,'ag':person.session_generation})
    monkeypatch.setattr(frogman_settings.account_audit,'deliver_after_write',lambda store:None)
    headers={'Authorization':'Bearer '+token}
    secret='SYNTHETIC_PRIVATE_CONNECTION_TOKEN'
    with TestClient(app()) as client:
        initial=client.get('/api/frogman/settings',headers=headers)
        assert initial.status_code==200 and initial.json()['version']==1
        result=client.put('/api/frogman/settings',headers=headers,json={'expected':1,'enabled':True,'origin':'https://pbx.example.invalid','token':secret})
        assert result.status_code==200 and result.json()['token_set'] is True
        assert secret not in result.text
        assert frogman_settings.read_private()['token']==secret
        changed=client.put('/api/frogman/settings',headers=headers,json={'expected':2,'enabled':True,'origin':'https://other.example.invalid'})
        assert changed.status_code==400 and secret not in changed.text
        invalid=client.put('/api/frogman/settings',headers=headers,json={'expected':2,'enabled':True,'origin':'https://pbx.example.invalid','token':'PRIVATE_INPUT\nHEADER_CONTROL'})
        assert invalid.status_code==400 and 'PRIVATE_INPUT' not in invalid.text
        assert client.put('/api/frogman/settings',headers=headers,json={'expected':1,'enabled':False,'origin':'https://pbx.example.invalid'}).status_code==409
        store.set_password(person.id,'replacement-password')
        assert client.put('/api/frogman/settings',headers=headers,json={'expected':2,'enabled':False,'origin':'https://pbx.example.invalid'}).status_code==401
        assert frogman_settings.read_private()['token']==secret
    with store.transaction() as db:
        audit=db.execute("SELECT changes FROM account_audit WHERE target='frogman'").fetchone()[0]
    assert secret not in audit
