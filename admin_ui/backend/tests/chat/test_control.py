"""Only one verified bot operation can read the enabled adapter's material."""
from concurrent.futures import ThreadPoolExecutor

import pytest

from services import bot_control
from services.accounts import AccountStore


@pytest.fixture
def site(tmp_path, monkeypatch):
    private = tmp_path / 'private'
    private.mkdir(mode=0o700)
    monkeypatch.setenv('AAVA_ADMIN_STATE_DIR', str(private))
    AccountStore()
    return private


def test_handshake_alone_exposes_only_enabled_adapter_secrets(site):
    initial = bot_control.public()
    tok = '123456789:synthetic_telegram_token_for_testing'
    key = 'ava-license-v1.fixture.signature'
    handshake = {'op':'handshake','api_version':2}
    assert bot_control.control(handshake)['channels'] == {}
    settings = bot_control.configure({'expected':initial['generation'],'enabled':True,
                                      'telegram_token':tok,'license_key':key}, actor='fixture')
    assert tok not in repr(settings) and key not in repr(settings)
    assert settings['telegram_token_set'] and settings['license_key_set']
    private = bot_control.control(handshake)
    assert private['channels'] == {'telegram':{'token':tok,'bot_name':'AVA'}} and private['license_key'] == key
    assert tok not in repr(bot_control.public())
    mismatch = bot_control.control({'op':'handshake','api_version':1})
    assert mismatch['compatible'] is False and tok not in repr(mismatch) and key not in repr(mismatch)
    with pytest.raises(bot_control.Stale):
        bot_control.configure({'expected':0,'enabled':False}, actor='fixture')
    bot_control.configure({'expected':settings['generation'],'enabled':False}, actor='fixture')
    disabled = bot_control.control(handshake)
    assert disabled['channels'] == {} and tok not in repr(disabled) and key not in repr(disabled)


def test_first_ack_is_version_bound_durable_and_cannot_move_clock(site, monkeypatch):
    tok = '123456789:synthetic_telegram_token_for_testing'
    cfg = bot_control.configure({'expected':0,'enabled':True,'telegram_token':tok}, actor='fixture')
    body = {'op':'connected','bot_id':'123456789','api_version':2,'generation':cfg['generation'],'install_id':cfg['install_id'],'channel':'telegram'}
    now = [100]
    monkeypatch.setattr(bot_control, '_now', lambda: now[0])
    with ThreadPoolExecutor(max_workers=4) as pool:
        replies = list(pool.map(lambda _:bot_control.control(body), range(6)))
    assert all(r['first_connected_at'] == 100 and tok not in repr(r) for r in replies)
    now[0] += 500
    assert bot_control.control(body)['first_connected_at'] == 100
    assert bot_control.public()['first_connected_at'] == 100
    with pytest.raises(ValueError):
        bot_control.control({**body,'at':50})
    with pytest.raises(bot_control.Stale):
        bot_control.control({**body,'install_id':'a'*32})


def test_health_is_bounded_and_value_free(site):
    initial = bot_control.public()
    base = {'op':'health','api_version':2,'generation':initial['generation'],'install_id':initial['install_id'],
            'channel':'telegram','state':'stopped','last_error':None,'count':0,
            'license_state':'idle','days_remaining':0,'warn':False}
    assert bot_control.control(base) == {'ok':True}
    for bad in [{'state':'token:fixture'},{'sender_id':'fixture'},{'last_error':'raw private text'},
                {'count':-1},{'license_state':'made-up'},{'who':'admin'},{'op':'call_tool'}]:
        with pytest.raises(ValueError):
            bot_control.control({**base,**bad})


def test_home_progress_reads_only_fresh_confirmed_state(site,monkeypatch):
    now = [100]
    monkeypatch.setattr(bot_control,'_now',lambda:now[0])
    assert bot_control.home_progress() == (False,False)
    cfg = bot_control.configure({'expected':0,'enabled':True,'telegram_token':'123456789:synthetic_telegram_token_for_testing'},actor='fixture')
    assert bot_control.home_progress() == (False,None)
    ident = {'api_version':2,'generation':cfg['generation'],'install_id':cfg['install_id'],'channel':'telegram'}
    bot_control.control({'op':'handshake','api_version':2})
    bot_control.control({'op':'connected','bot_id':'123456789',**ident})
    bot_control.control({'op':'health',**ident,'state':'ready','last_error':None,'count':0,
                         'license_state':'trial','days_remaining':30,'warn':False})
    assert bot_control.home_progress() == (True,True)
    now[0] += 61
    assert bot_control.home_progress() == (True,None)
    bot_control.configure({'expected':1,'enabled':False},actor='fixture')
    assert bot_control.home_progress() == (True,False)


def test_verified_control_reply_is_the_only_route_returning_the_telegram_token(site):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from fastapi import Depends, FastAPI
    from fastapi.testclient import TestClient
    from api import chat_gateway
    from services.chat_boundary import ChatBoundary, ChatVerifier
    from services.route_policy import enforce
    from src.core.admin_request_auth import signature_input, signed_timestamp
    import hashlib
    import secrets

    tok = '123456789:synthetic_telegram_token_for_testing'
    bot_control.configure({'expected':0,'enabled':True,'telegram_token':tok},actor='fixture')
    path = site/'bot.pub'
    seed = Ed25519PrivateKey.generate()
    path.write_bytes(seed.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw))
    path.chmod(0o644)
    app = FastAPI(dependencies=[Depends(enforce)])
    app.include_router(chat_gateway.router)
    app.add_middleware(ChatBoundary,verifier=ChatVerifier(path),peer_ip='172.31.4.2')
    async def ingress(scope, receive, send):
        await app({**scope,'ava.socket_peer':tuple(scope['client'])}, receive, send)
    data = b'{"op":"handshake","api_version":2}'
    dest = '/internal/chat/control'
    client = TestClient(ingress, client=('172.31.4.2',3))
    def headers():
        stamp,nonce = signed_timestamp(),secrets.token_hex(16)
        return {'Content-Type':'application/json','X-AVA-Nonce':nonce,'X-AVA-Timestamp':stamp,
                'X-AVA-Content-SHA256':hashlib.sha256(data).hexdigest(),
                'X-AVA-Signature':seed.sign(signature_input('POST',dest,data,stamp,nonce)).hex()}
    result = client.post(dest,content=data,headers=headers())
    assert result.status_code == 200 and result.json()['channels']['telegram']['token'] == tok
    assert result.headers['cache-control'] == 'no-store'
    for bad in [{}, {'Authorization':'Bearer local-fixture'}, {**headers(),'X-AVA-On-Behalf-Of':'owner'}]:
        rejected = client.post(dest,content=data,headers=bad)
        assert rejected.status_code in {401,403} and tok not in rejected.text
    rejected = TestClient(ingress,client=('127.0.0.1',3)).post(dest,content=data,headers=headers())
    assert rejected.status_code in {401,403} and tok not in rejected.text


def test_storage_failure_preserves_unknown_first_connection(site, monkeypatch):
    import sqlite3
    monkeypatch.setattr(bot_control.sqlite3, "connect", lambda *a, **kw: (_ for _ in ()).throw(sqlite3.OperationalError()))
    assert bot_control.home_progress() == (None, None)


def test_start_link_uses_only_current_connected_bot_username(site):
    cfg = bot_control.configure({'expected':0,'enabled':True,'telegram_token':'123456789:synthetic_telegram_token_for_testing'},actor='fixture')
    from services import chat_links
    user = AccountStore().create('operator', 'fixture-password', 'viewer', ())
    with pytest.raises(chat_links.Refused):
        chat_links.issue(user.id, 'telegram')
    body = {'op':'connected','bot_id':'123456789','api_version':2,'channel':'telegram','install_id':cfg['install_id'],'generation':cfg['generation']}
    with pytest.raises(ValueError):
        bot_control.control({**body,'bot_username':'path/example.com'})
    bot_control.control({**body,'bot_username':'FixtureBot'})
    issued = chat_links.issue(user.id, 'telegram')
    assert issued['start_url'] == 'https://t.me/FixtureBot?start=' + issued['code']
    bot_control.configure({'expected':1,'enabled':False},actor='fixture')
    with pytest.raises(chat_links.Refused):
        chat_links.issue(user.id, 'telegram')


def test_bot_configuration_and_activity_setting_publish_value_free_revisions(site):
    from services import assistant_actions
    from services.revisions import RevisionStore
    tok = '123456789:synthetic_telegram_token_for_testing'
    bot_control.configure({'expected':0,'enabled':True,'telegram_token':tok},actor='fixture')
    assistant_actions.set_capture(True,expected=False,actor='fixture')
    revisions = RevisionStore()
    bot = revisions.list(target='ava_bot')
    assert len(bot) == 1 and bot[0].has_secret_change and tok not in repr(bot[0])
    assert len(revisions.list(target='chat_activity')) == 1


def test_explicit_reconnect_rotates_configuration_once_without_compose(site):
    cfg=bot_control.configure({'expected':0,'enabled':True,'telegram_token':'123456789:synthetic_telegram_token_for_testing'},actor='fixture')
    updated=bot_control.configure({'expected':cfg['generation'],'reconnect':True},actor='fixture')
    assert updated['generation']==cfg['generation']+1 and updated['telegram_token_set']
    with pytest.raises(bot_control.Stale):
        bot_control.configure({'expected':cfg['generation'],'reconnect':True},actor='fixture')


def test_retry_uses_only_the_fixed_optional_installer_and_withholds_its_output(site, monkeypatch):
    from api import system
    from unittest.mock import Mock
    from services import host_network_check,update_preflight,optional_migrations
    monkeypatch.setattr(host_network_check,'check',lambda *a,**k:{'findings':[]})
    preflight=Mock(return_value={})
    monkeypatch.setattr(update_preflight,'check',preflight)
    monkeypatch.setattr(system,'_project_host_root_from_admin_ui_container',lambda:'/synthetic/installation')
    monkeypatch.setenv('COMPOSE_PROJECT_NAME','fixture-operator')
    run=Mock(return_value=(0,'private fixture output'))
    monkeypatch.setattr(system,'_run_updater_ephemeral',run)
    assert bot_control.retry_install() == {'status':'started'}
    assert run.call_args.args == ('/synthetic/installation',)
    preflight.assert_called_once_with('/synthetic/installation',['ava_bot'])
    assert run.call_args.kwargs['env']['COMPOSE_PROJECT_NAME'] == 'fixture-operator'
    assert run.call_args.kwargs['command'] == 'exec bash "$PROJECT_ROOT/scripts/optional-bot.sh"'
    run.return_value=(1,'private fixture output')
    with pytest.raises(bot_control.PackageUnavailable):
        bot_control.retry_install()
    bot_control.control({'op':'handshake','api_version':2})
    # A current heartbeating bot-only package has a committed captured intent.
    # The updater mock above intentionally does not run the real transaction.
    with AccountStore().transaction() as db:
        operation=optional_migrations.begin(db,kind='initialize',direction='forward',source='none',
            destination='/var/lib/ava-bot/harness',install_id='synthetic',authoritative='none',manifest_sha256=None,
            intent={'bot':{'installed':True,'disabled':False},'agent':{'installed':False},
                    'AVA_AGENT_ENABLED':None,'tools_enabled':False})
        optional_migrations.complete(db,operation['id'],optional_migrations.marker(operation))
    calls = run.call_count
    assert bot_control.retry_install() == {'status':'running'} and run.call_count == calls


def test_handshake_time_never_rewinds_after_control_or_store_restart(site, monkeypatch):
    now = [100]
    monkeypatch.setattr(bot_control, "_now", lambda: now[0])
    cfg = bot_control.configure({"expected":0,"enabled":True,"telegram_token":"123456789:synthetic_telegram_token_for_testing"},actor="fixture")
    identity = {"api_version":2,"channel":"telegram","install_id":cfg["install_id"],"generation":cfg["generation"]}
    assert bot_control.control({"op":"handshake","api_version":2})["core_time"] == 100
    bot_control.control({"op":"connected","bot_id":"123456789",**identity})
    now[0] += 42 * 86400
    bot_control.control({"op":"health", **identity, "state":"ready","last_error":None,
        "count":0,"license_state":"lapsed","days_remaining":0,"warn":False})
    latest = now[0]
    now[0] = 101
    # All service calls reopen SQLite; discard the store and use a fresh connection for this handshake.
    AccountStore()
    assert bot_control.control({"op":"handshake","api_version":2})["core_time"] == latest
    now[0] = latest + 10
    assert bot_control.control({"op":"handshake","api_version":2})["core_time"] == latest + 10
