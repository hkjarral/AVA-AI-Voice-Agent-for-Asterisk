"""Checklist uses current observations and only an administrator can dismiss it."""
from contextlib import closing
import sqlite3
from unittest.mock import AsyncMock
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
import pytest

from services.principal import Principal, get_principal
from services.route_policy import enforce


@pytest.fixture
def setup(tmp_path,monkeypatch):
    from api import live_status, wizard
    from services import checklist
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR",str(tmp_path))
    monkeypatch.setenv("AGENTS_DB_PATH",str(tmp_path/"agents.db"))
    monkeypatch.setattr(wizard,"ENV_PATH",tmp_path/".env")
    (tmp_path/".env").write_text("")
    snapshot={"components":{"ai_engine":{"state":"ready","freshness":"fresh","details":{"ari_connected":True}},
                    "local_ai_server":{"state":"ready","freshness":"fresh","details":{"models":{key:{"loaded":True}
                                    for key in ("stt","llm","tts")}}}}}
    monkeypatch.setattr(live_status,"get_live_status",AsyncMock(return_value=snapshot))
    monkeypatch.setattr(checklist,"_key",lambda: b"generated synthetic signing fixture")
    return checklist,snapshot,tmp_path


def states(result):
    return {i["id"]:i["state"] for i in result["items"]}


@pytest.mark.asyncio
async def test_current_facts_regress_and_dismissal_persists_without_freezing_progress(setup):
    svc,snapshot,tmp=setup
    assert states(await svc.read())=={"pbx":"done","provider":"done","agent":"todo","test_call":"unknown","chat":"unknown"}
    svc.dismiss()
    with closing(sqlite3.connect(tmp/"agents.db")) as db, db:
        db.execute("CREATE TABLE agents(slug TEXT,is_active INTEGER)")
        db.execute("INSERT INTO agents VALUES('desk',1)")
    snapshot["components"]["ai_engine"]["details"]["ari_connected"]=False
    snapshot["components"]["local_ai_server"]["details"]["models"]["llm"]["loaded"]=False
    latest=await svc.read()
    assert latest["dismissed"] and states(latest)["agent"]=="done"
    assert states(latest)["pbx"]=="todo" and states(latest)["provider"]=="todo"
    snapshot["components"]["ai_engine"]["freshness"]="stale"
    assert states(await svc.read())["pbx"]=="unknown"


@pytest.mark.asyncio
async def test_verified_cloud_credential_is_bound_to_current_saved_value_and_expires(setup,monkeypatch):
    from api import wizard
    svc,snapshot,tmp=setup
    snapshot["components"]["local_ai_server"]["state"]="unreachable"
    snapshot["components"]["ai_engine"]["details"]["providers"]={"openai":{"ready":True}}
    clock=[2000000000]
    monkeypatch.setattr(svc,"_now",lambda:clock[0])
    value="generated-sample-cloud-key"
    wizard.ENV_PATH.write_text("OPENAI_API_KEY="+value)
    assert states(await svc.read())["provider"]=="unknown"
    import httpx
    code = [200]
    class Vendor:
        async def __aenter__(self): return self
        async def __aexit__(self,*_): pass
        async def get(self,url,**options):
            assert options["headers"]["Authorization"]=="Bearer "+value
            return httpx.Response(code[0],json={})
    monkeypatch.setattr(httpx,"AsyncClient",Vendor)
    assert (await wizard.validate_api_key(wizard.ApiKeyValidation(provider="openai")))["valid"]
    assert states(await svc.read())["provider"]=="done"
    wizard.ENV_PATH.write_text("OPENAI_API_KEY=changed-fixture")
    assert states(await svc.read())["provider"]=="unknown"
    wizard.ENV_PATH.write_text("OPENAI_API_KEY="+value)
    clock[0]+=svc.VERIFICATION_TTL+1
    assert states(await svc.read())["provider"]=="unknown"
    code[0]=401
    await wizard.validate_api_key(wizard.ApiKeyValidation(provider="openai"))
    assert states(await svc.read())["provider"]=="todo"
    assert value.encode() not in (tmp/"alerts.db").read_bytes()


def test_checklist_routes_have_separate_grants(setup):
    from api import alerts as routes
    app=FastAPI(dependencies=[Depends(enforce)])
    app.include_router(routes.router,prefix="/api")
    actor=[Principal("user","viewer-id","viewer",frozenset({"config.read"}),False)]
    app.dependency_overrides[get_principal]=lambda:actor[0]
    client=TestClient(app)
    assert client.get("/api/home/checklist").status_code==200
    assert client.post("/api/home/checklist/dismiss").status_code==403
    actor[0]=Principal("user","admin-id","admin",frozenset({"config.read"}),True)
    assert client.post("/api/home/checklist/dismiss").status_code==200
    assert client.get("/api/home/checklist").json()["dismissed"]


@pytest.mark.asyncio
async def test_normal_providers_page_verification_binds_an_official_authenticated_response(setup,monkeypatch):
    import httpx
    import settings
    from api import config,wizard
    svc,snapshot,tmp=setup
    snapshot["components"]["local_ai_server"]["state"]="unreachable"
    wizard.ENV_PATH.write_text("OPENAI_API_KEY=synthetic-provider-key")
    monkeypatch.setattr(settings,"ENV_PATH",wizard.ENV_PATH)
    monkeypatch.setattr(settings,"CONFIG_PATH",tmp/"installed.yaml")
    monkeypatch.setattr(config,"_read_merged_config_dict",lambda:{"providers":{"openai_realtime":{"type":"openai_realtime"}}})
    class MockVendor:
        def __init__(self,**_): pass
        async def __aenter__(self): return self
        async def __aexit__(self,*_): pass
        async def get(self,url,**kwargs):
            assert url=="https://api.openai.com/v1/models"
            return httpx.Response(200,json={"data":[]})
    monkeypatch.setattr(httpx,"AsyncClient",MockVendor)
    result=await config.test_provider_connection(config.ProviderTestRequest(name="openai_realtime",
                                                        config={"type":"openai_realtime","turn_detection":{}}))
    assert result["success"]
    assert states(await svc.read())["provider"]=="done"


@pytest.mark.asyncio
async def test_modular_auth_receipt_requires_verified_vendor_origin_and_authentication_level(setup):
    from services import checklist
    svc,snapshot,tmp=setup
    snapshot["components"]["local_ai_server"]["state"]="unreachable"
    value="generated-modular-fixture"
    (tmp/".env").write_text("GROQ_API_KEY="+value)
    for uri,level in [("https://fixture.invalid/openai/v1/models","authentication"),
                      ("https://api.groq.com/openai/v1/models","reachability")]:
        await checklist.note_modular_verification(uri,value,200,level)
        assert states(await svc.read())["provider"]=="unknown"
    await checklist.note_modular_verification("https://api.groq.com/openai/v1/models",value,200,"authentication")
    assert states(await svc.read())["provider"]=="done"
    await checklist.note_modular_verification("https://api.groq.com/openai/v1/models",value,429,"none")
    assert states(await svc.read())["provider"]=="unknown"
    await checklist.note_modular_verification("https://api.groq.com/openai/v1/models",value,403,"none")
    assert states(await svc.read())["provider"]=="todo"


@pytest.mark.asyncio
async def test_mock_local_models_and_unhealthy_engine_cannot_complete_live_steps(setup):
    svc,snapshot,_=setup
    snapshot["components"]["ai_engine"]["state"]="error"
    snapshot["components"]["local_ai_server"]["details"]["config"]={"mock_models":True}
    value=states(await svc.read())
    assert value["provider"]=="todo" and value["pbx"]=="unknown"


@pytest.mark.asyncio
@pytest.mark.parametrize(("status","wizard_valid","observed"),[(200,True,"done"),(429,True,"unknown"),(403,False,"todo")])
async def test_google_wizard_advisory_and_project_denial_are_distinct_observations(setup,monkeypatch,status,wizard_valid,observed):
    import httpx
    from api import wizard
    svc,snapshot,tmp=setup
    snapshot["components"]["local_ai_server"]["state"]="unreachable"
    (tmp/".env").write_text("GOOGLE_API_KEY=synthetic-google-fixture")
    class Vendor:
        async def __aenter__(self): return self
        async def __aexit__(self,*_): pass
        async def get(self,url,**options):
            assert url=="https://generativelanguage.googleapis.com/v1beta/models"
            return httpx.Response(status,json={"models":[]})
    monkeypatch.setattr(httpx,"AsyncClient",Vendor)
    result=await wizard.validate_api_key(wizard.ApiKeyValidation(provider="google"))
    assert result["valid"] is wizard_valid
    assert states(await svc.read())["provider"]==observed
