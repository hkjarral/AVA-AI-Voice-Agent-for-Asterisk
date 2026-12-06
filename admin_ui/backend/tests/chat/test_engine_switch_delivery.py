"""Use real policy/settings, native confirmation and grouped engine writes."""
import asyncio
from contextlib import closing
import json

import pytest

from agents_store import AgentsStore
from .test_apply import people, delivered


@pytest.fixture
def configured(people,tmp_path,monkeypatch):
    import settings
    from services import chat_engine_health as health
    monkeypatch.setenv("AGENTS_DB_PATH",str(tmp_path/"agents.db"))
    monkeypatch.setattr(settings,"CONFIG_PATH",str(tmp_path/"base.yaml"))
    monkeypatch.setattr(settings,"LOCAL_CONFIG_PATH",str(tmp_path/"local.yaml"))
    monkeypatch.setattr(settings,"ENV_PATH",str(tmp_path/".env"))
    (tmp_path/"base.yaml").write_text("default_provider: local\nproviders:\n  local:\n    type: local\n    enabled: true\n  backup:\n    type: local\n    enabled: true\n")
    (tmp_path/"local.yaml").write_text("{}\n")
    (tmp_path/".env").write_text("")
    with AgentsStore() as db:
        for slug in ("desk","sales"):
            db.create(display_name=slug,slug=slug,provider="local",prompt="Help",greeting="Hello")
    async def probe(*args): return True
    monkeypatch.setattr(health,"_probe",probe)
    from services import chat_engine_settings as backups,chat_action_settings as controls
    store,(first,second,_) = people
    backups.configure("backup",{},expected=1,actor=first.on_behalf_of)
    for name in ("engine.switch","engine.switch_back"):
        controls.configure_action(name,True,expected=1,actor=first.on_behalf_of)
    assert health.check("backup")["serviceable"] and health.check("local")["serviceable"]
    return store,first,second


def test_actual_native_dispatch_and_other_administrator_switch_back(configured):
    from services import chat_actions,chat_action_dispatch as dispatch
    from services.revisions import RevisionStore
    store,first,second=configured
    offer=chat_actions.request(first,first.external_id,"engine.switch",{"all_agents_on":"local"})
    assert offer and offer[1],offer
    proof=offer[1]
    assert "desk" in str(offer[0]) and "sales" in str(offer[0]) and "backup" in str(offer[0])
    delivered(store,first,proof,"engine-native")
    result=dispatch.decide(first,first.external_id,action="confirm",native="engine-native",proof=proof)
    assert "Switched" in str(result),result
    assert dispatch.decide(first,first.external_id,action="confirm",native="engine-native",proof=proof)==result
    with AgentsStore() as db: assert {row["provider"] for row in db.list_all()}=={"backup"}
    rev=RevisionStore().last_committed("agent:desk").rev
    back=chat_actions.request(second,second.external_id,"engine.switch_back",{"revision":rev})
    assert back and back[1],back
    delivered(store,second,back[1],"back-native")
    result=dispatch.decide(second,second.external_id,action="confirm",native="back-native",proof=back[1])
    assert "restored" in str(result),result
    with AgentsStore() as db: assert {row["provider"] for row in db.list_all()}=={"local"}
    with store.transaction() as db:
        assert db.execute("SELECT count(*) FROM chat_action_intents WHERE state='done'").fetchone()[0]==2
        assert db.execute("SELECT count(*) FROM chat_action_usage").fetchone()[0]==2


def test_schema36_upgrade_creates_presets_and_health_receipts(configured):
    from services.accounts import AccountStore
    store,_,_=configured
    with store.transaction() as db:
        db.execute("DROP TABLE chat_engine_backups")
        db.execute("DROP TABLE chat_engine_health")
        db.execute("DELETE FROM schema_migrations WHERE version>=37")
        db.execute("PRAGMA user_version=36")
    upgraded=AccountStore()
    with closing(upgraded._connect()) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0]>=37
        assert json.loads(db.execute("SELECT document FROM chat_engine_backups").fetchone()[0])=={"default":None,"overrides":{}}
        assert db.execute("SELECT count(*) FROM chat_engine_health").fetchone()[0]==0


def test_receipt_expires_and_rejects_config_model_or_credential_rotation(configured,monkeypatch):
    from services import chat_engine_health as health
    from services.chat_engine_switch import _config
    assert health.serviceable("backup",_config())
    cfg=_config()
    cfg["providers"]["backup"]["model"]="different"
    assert not health.serviceable("backup",cfg)
    monkeypatch.setenv("LOCAL_WS_AUTH_TOKEN","changed")
    assert not health.serviceable("backup",_config())
    monkeypatch.delenv("LOCAL_WS_AUTH_TOKEN")
    now=health._now()
    monkeypatch.setattr(health,"_now",lambda:now+601)
    assert not health.serviceable("backup",_config())


def test_timeout_check_revokes_a_prior_positive_receipt(configured,monkeypatch):
    from services import chat_engine_health as health
    from services.chat_engine_switch import _config
    async def timeout(*args): raise asyncio.TimeoutError()
    monkeypatch.setattr(health,"_probe",timeout)
    assert not health.check("backup")["serviceable"]
    assert not health.serviceable("backup",_config())


def test_backup_settings_route_requires_own_admin_session_and_version(configured):
    from fastapi import FastAPI,Depends
    from fastapi.testclient import TestClient
    from api.chat_actions import router
    from services.route_policy import enforce,get_principal
    from services.principal import Principal
    app=FastAPI(dependencies=[Depends(enforce)])
    app.include_router(router,prefix="/api/chat")
    actor=configured[1].on_behalf_of
    app.dependency_overrides[get_principal]=lambda:actor
    client=TestClient(app)
    path="/api/chat/actions/backups"
    current=client.get(path)
    assert current.status_code==200 and current.headers["cache-control"]=="no-store"
    assert current.json()["default"]=="backup"
    body={"default":"backup","overrides":{"desk":"local"},"expected":current.json()["version"]}
    assert client.put(path,json=body).status_code==200
    assert client.put(path,json=body).status_code==409
    assert client.put(path,json={**body,"expected":3,"default":"missing"}).status_code==422
    viewer=Principal("user","viewer","viewer",frozenset({"config.read"}),False)
    app.dependency_overrides[get_principal]=lambda:viewer
    assert client.get(path).status_code==403
    assert client.post("/api/chat/actions/engine-check/backup").status_code==403


@pytest.mark.asyncio
async def test_manual_cloud_check_accepts_exact_model_session_without_generating(monkeypatch):
    import websockets
    from services import chat_engine_health as health
    connections=[]
    class Socket:
        def __init__(self,*args,**kwargs): connections.append((args,kwargs))
        async def __aenter__(self): return self
        async def __aexit__(self,*args): pass
        async def recv(self): return json.dumps({"type":"session.created","session":{"model":"gpt-realtime"}})
    monkeypatch.setattr(websockets,"connect",Socket)
    cfg={"providers":{"backup":{"type":"openai_realtime","enabled":True,"api_key":"synthetic",
                                  "model":"gpt-realtime","base_url":"wss://api.openai.com/v1/realtime"}}}
    assert await health._probe("backup",cfg)
    assert len(connections)==1
    args,kwargs=connections[0]
    assert args==("wss://api.openai.com/v1/realtime?model=gpt-realtime",)
    assert kwargs["additional_headers"]=={"Authorization":"Bearer synthetic"}
    assert kwargs["open_timeout"]==3 and kwargs["proxy"] is None
    # Socket deliberately has no send() method: the check cannot ask for a
    # generated answer, send audio, or attach caller tools/instructions.


@pytest.mark.asyncio
@pytest.mark.parametrize("fault",["different_model","wrong_event","unsafe_endpoint","unsupported"])
async def test_cloud_check_refuses_incomplete_or_wrong_destination_evidence(monkeypatch,fault):
    import websockets
    from services import chat_engine_health as health
    class Socket:
        def __init__(self,*args,**kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self,*args): pass
        async def recv(self): return json.dumps({"type":"error" if fault=="wrong_event" else "session.created",
                                               "session":{"model":"other" if fault=="different_model" else "gpt-realtime"}})
    monkeypatch.setattr(websockets,"connect",Socket)
    block={"type":"openai_realtime","api_key":"synthetic","model":"gpt-realtime",
           "base_url":"wss://outside.invalid/v1/realtime" if fault=="unsafe_endpoint" else "wss://api.openai.com/v1/realtime"}
    if fault=="unsupported": block["type"]="unknown_kind"
    assert not await health._probe("backup",{"providers":{"backup":block}})


@pytest.mark.parametrize('offset,success',[(599,True),(600,False)])
def test_review_approval_full_window_after_slow_issuance(configured,monkeypatch,offset,success):
    from services import chat_actions,chat_action_dispatch as dispatch,chat_approval,chat_engine_health as health
    store,person,_=configured
    clock=[int(dispatch._now())]
    monkeypatch.setattr(dispatch,'_now',lambda:clock[0])
    monkeypatch.setattr(chat_approval,'_now',lambda:clock[0])
    monkeypatch.setattr(health,'_now',lambda:clock[0])
    original=dispatch.issue
    def slow_issue(*args,**kwargs):
        clock[0]+=121
        return original(*args,**kwargs)
    monkeypatch.setattr(dispatch,'issue',slow_issue)
    offer=chat_actions.request(person,person.external_id,'engine.switch',{'all_agents_on':'local'})
    assert offer and offer[1]
    delivered(store,person,offer[1],'slow-native')
    clock[0]+=offset
    result=dispatch.decide(person,person.external_id,action='confirm',native='slow-native',proof=offer[1])
    with AgentsStore() as db:
        assert {row['provider'] for row in db.list_all()}==({'backup'} if success else {'local'}),result
