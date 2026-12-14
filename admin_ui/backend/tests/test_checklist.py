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
    import settings
    from api import live_status, wizard
    from services import checklist
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR",str(tmp_path))
    monkeypatch.setenv("AGENTS_DB_PATH",str(tmp_path/"agents.db"))
    monkeypatch.setattr(wizard,"ENV_PATH",tmp_path/".env")
    monkeypatch.setattr(settings, "CONFIG_PATH", tmp_path / "installed.yaml")
    monkeypatch.setattr(settings, "LOCAL_CONFIG_PATH", tmp_path / "override.yaml")
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(tmp_path / "calls.db"))
    (tmp_path / "installed.yaml").write_text("default_provider: local")
    with closing(sqlite3.connect(tmp_path / "agents.db")) as db, db:
        db.execute("CREATE TABLE agents(slug TEXT,is_active INTEGER)")
    (tmp_path/".env").write_text("")
    snapshot={"components":{"ai_engine":{"state":"ready","freshness":"fresh","details":{"ari_connected":True}},
                    "local_ai_server":{"state":"ready","freshness":"fresh","details":{"models":{key:{"loaded":True}
                                    for key in ("stt","llm","tts")}}}}}
    monkeypatch.setattr(live_status,"get_live_status",AsyncMock(return_value=snapshot))
    from services import connection_check
    async def connection():
        from types import SimpleNamespace
        engine = snapshot["components"]["ai_engine"]
        state = "unknown"
        if engine["freshness"] == "fresh" and engine["state"] in ("ready", "degraded"):
            state = "pass" if engine["details"]["ari_connected"] else "fail"
        return [SimpleNamespace(id="asterisk_connected", status=state)]
    monkeypatch.setattr(connection_check, "cached_checks", connection)
    monkeypatch.setattr(checklist,"_key",lambda: b"generated synthetic signing fixture")
    return checklist,snapshot,tmp_path


def states(result):
    return {i["id"]:i["state"] for i in result["items"]}


@pytest.mark.asyncio
async def test_current_facts_regress_and_dismissal_persists_without_freezing_progress(setup):
    svc,snapshot,tmp=setup
    assert states(await svc.read())=={"pbx":"done","provider":"done","agent":"todo","test_call":"unknown","chat":"todo","dialplan":"unknown","test_agent":"unknown"}
    svc.dismiss()
    with closing(sqlite3.connect(tmp/"agents.db")) as db, db:
        db.execute("INSERT INTO agents VALUES('desk',1)")
    snapshot["components"]["ai_engine"]["details"]["ari_connected"]=False
    snapshot["components"]["local_ai_server"]["details"]["models"]["llm"]["loaded"]=False
    latest=await svc.read()
    assert latest["dismissed"] and states(latest)["agent"]=="done"
    assert states(latest)["pbx"]=="todo" and states(latest)["provider"]=="todo"
    snapshot["components"]["ai_engine"]["freshness"]="stale"
    assert states(await svc.read())["pbx"]=="unknown"


@pytest.mark.asyncio
async def test_verified_cloud_credential_is_bound_to_current_saved_value_across_restarts_and_age(setup,monkeypatch):
    from api import wizard
    svc,snapshot,tmp=setup
    snapshot["components"]["local_ai_server"]["state"]="unreachable"
    (tmp / "installed.yaml").write_text("default_provider: openai_realtime")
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
    clock[0] += 366 * 24 * 3600
    assert states(await svc.read())["provider"]=="done"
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
    assert client.post("/api/home/checklist/dismiss?item=chat").status_code==403
    actor[0]=Principal("user","admin-id","admin",frozenset({"config.read"}),True)
    assert client.post("/api/home/checklist/dismiss?item=unknown").status_code==422
    assert client.post("/api/home/checklist/dismiss?item=chat").status_code==200
    assert not client.get("/api/home/checklist").json()["dismissed"]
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
    monkeypatch.setattr(config,"_read_merged_config_dict",lambda:{"default_provider":"openai_realtime","providers":{"openai_realtime":{"type":"openai_realtime"}}})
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
    (tmp / "installed.yaml").write_text("default_provider: groq_llm\nproviders: {groq_llm: {type: groq}}")
    value="generated-modular-fixture"
    (tmp/".env").write_text("GROQ_API_KEY="+value)
    for uri,level in [("https://fixture.invalid/openai/v1/models","authentication"),
                      ("https://api.groq.com/openai/v1/models","reachability")]:
        await checklist.note_modular_verification(uri,value,200,level)
        assert states(await svc.read())["provider"]=="unknown"
    await checklist.note_modular_verification("https://api.groq.com/openai/v1/models",value,200,"authentication")
    assert states(await svc.read())["provider"]=="done"
    await checklist.note_modular_verification("https://api.groq.com/openai/v1/models",value,429,"none")
    assert states(await svc.read())["provider"]=="done"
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
    (tmp / "installed.yaml").write_text("default_provider: google_live")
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


@pytest.mark.asyncio
async def test_history_recognizes_only_completed_calls_and_their_actual_route(setup):
    svc, _, tmp = setup
    (tmp / "installed.yaml").write_text("default_provider: support\nproviders: {support: {type: openai_realtime}}")
    history = tmp / "calls.db"
    assert states(await svc.read())["provider"] == "unknown"
    assert not history.exists()
    with closing(sqlite3.connect(history)) as db, db:
        db.execute("CREATE TABLE call_records(provider_name, pipeline_name, outcome)")
        db.executemany("INSERT INTO call_records VALUES(?,NULL,?)",
                       [("support", outcome) for outcome in ("failed", "error", "abandoned", "no_input_timeout")])
        db.execute("ALTER TABLE call_records ADD COLUMN routing_method TEXT")
        db.execute("INSERT INTO call_records VALUES('support',NULL,'completed','system_phone')")
    initial = states(await svc.read())
    assert initial["test_call"] == "unknown" and initial["provider"] == "unknown"
    with closing(sqlite3.connect(history)) as db, db:
        db.execute("INSERT INTO call_records(provider_name,pipeline_name,outcome) VALUES('another-instance',NULL,'completed')")
    old = states(await svc.read())
    assert old["test_call"] == "done" and old["provider"] == "unknown"
    with closing(sqlite3.connect(history)) as db, db:
        db.execute("INSERT INTO call_records(provider_name,pipeline_name,outcome) VALUES('support',NULL,'completed')")
    assert states(await svc.read())["provider"] == "done"
    (tmp / "override.yaml").write_text("active_pipeline: office")
    assert states(await svc.read())["provider"] == "unknown"
    with closing(sqlite3.connect(history)) as db, db:
        db.execute("INSERT INTO call_records(provider_name,pipeline_name,outcome) VALUES('pipeline','office','completed')")
    assert states(await svc.read())["provider"] == "done"


@pytest.mark.asyncio
async def test_only_active_instances_current_credential_can_establish_validation(setup):
    svc, _, tmp = setup
    (tmp / "installed.yaml").write_text("default_provider: office\nproviders: {office: {type: openai_realtime, api_key_env: OFFICE_KEY}}")
    (tmp / ".env").write_text("OFFICE_KEY=office-fixture\nOPENAI_API_KEY=other-fixture\nDEEPGRAM_API_KEY=unused-fixture")
    svc.record_verification("deepgram", "unused-fixture", True)
    svc.record_verification("openai", "other-fixture", True)
    assert states(await svc.read())["provider"] == "unknown"
    svc.record_verification("openai", "office-fixture", False)
    assert states(await svc.read())["provider"] == "todo"
    svc.record_verification("openai", "office-fixture", True)
    svc.record_verification("openai", "other-fixture", False)
    assert states(await svc.read())["provider"] == "done"


@pytest.mark.asyncio
async def test_unknown_older_or_unreadable_history_does_not_degrade_working_facts(setup):
    svc, _, tmp = setup
    with closing(sqlite3.connect(tmp / "calls.db")) as db, db:
        db.execute("CREATE TABLE call_records(outcome)")
        db.execute("INSERT INTO call_records VALUES('completed')")
    assert states(await svc.read())["test_call"] == "done"
    (tmp / "calls.db").write_bytes(b"synthetic invalid database")
    result = states(await svc.read())
    assert result["provider"] == "done" and result["test_call"] == "done"


@pytest.mark.asyncio
async def test_previous_success_still_establishes_setup_after_call_history_retention(setup):
    svc, _, tmp = setup
    (tmp / "installed.yaml").write_text("default_provider: support")
    history = tmp / "calls.db"
    with closing(sqlite3.connect(history)) as db, db:
        db.execute("CREATE TABLE call_records(provider_name, outcome)")
        db.execute("INSERT INTO call_records VALUES('support','completed')")
    first = states(await svc.read())
    assert first["test_call"] == first["provider"] == "done"
    with closing(sqlite3.connect(history)) as db, db:
        db.execute("DELETE FROM call_records")
    later = states(await svc.read())
    assert later["test_call"] == later["provider"] == "done"


@pytest.mark.asyncio
async def test_saved_managed_provider_verify_records_credential_with_real_route(setup, monkeypatch):
    import httpx
    from api import config
    svc, snapshot, tmp = setup
    snapshot["components"]["local_ai_server"]["state"] = "unreachable"
    (tmp / "installed.yaml").write_text("default_provider: office\nproviders: {office: {type: openai_realtime, api_key_env: OFFICE_KEY}}")
    (tmp / ".env").write_text("OFFICE_KEY=offline-fixture")
    monkeypatch.setenv("OFFICE_KEY", "offline-fixture")
    class Vendor:
        def __init__(self, **kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *_): pass
        async def get(self, url, **options):
            return httpx.Response(200)
    monkeypatch.setattr(httpx, "AsyncClient", Vendor)
    assert (await config.verify_provider_credentials("office"))["status"] == "success"
    assert states(await svc.read())["provider"] == "done"


@pytest.mark.asyncio
async def test_unknown_when_history_unreadable_before_any_completion(setup):
    svc, _, tmp = setup
    (tmp / "calls.db").write_bytes(b"invalid synthetic file")
    result = states(await svc.read())
    assert result["provider"] == "done" and result["test_call"] == "unknown"


@pytest.mark.asyncio
async def test_custom_modular_endpoint_does_not_inherit_an_official_vendors_observation(setup):
    svc, _, tmp = setup
    (tmp / "installed.yaml").write_text("default_provider: support_llm\nproviders: {support_llm: {type: openai, api_key_env: OFFICE_KEY, base_url: https://example.invalid/v1}}")
    (tmp / ".env").write_text("OFFICE_KEY=fixture")
    svc.record_verification("openai", "fixture", True)
    assert states(await svc.read())["provider"] == "unknown"


@pytest.mark.asyncio
async def test_old_receipt_survives_table_upgrade_and_explicit_recheck(setup):
    svc, _, tmp = setup
    (tmp / "installed.yaml").write_text("default_provider: openai_realtime")
    (tmp / ".env").write_text("OPENAI_API_KEY=synthetic")
    with closing(sqlite3.connect(tmp / "alerts.db")) as db, db:
        db.execute("CREATE TABLE key_checks(provider TEXT PRIMARY KEY, proof TEXT, verified_at REAL, valid INTEGER)")
        db.execute("INSERT INTO key_checks VALUES('openai', ?, 1, 1)", (svc._proof(svc._key(), "openai", "synthetic"),))
    assert states(await svc.read())["provider"] == "done"
    svc.record_verification("openai", "synthetic", False)
    assert states(await svc.read())["provider"] == "todo"


@pytest.mark.asyncio
async def test_transient_or_public_response_cannot_reverse_auth_observations(setup):
    svc, _, tmp = setup
    (tmp / "installed.yaml").write_text("default_provider: openai_realtime")
    (tmp / ".env").write_text("OPENAI_API_KEY=fixture")
    for status, expected in ((503, "unknown"), (200, "done"), (503, "done"), (403, "todo"), (500, "todo")):
        await svc.note_http_verification("openai", "fixture", status)
        assert states(await svc.read())["provider"] == expected
    (tmp / "installed.yaml").write_text("default_provider: office_llm\nproviders: {office_llm: {type: openai, api_key_env: OPENAI_API_KEY, base_url: https://openrouter.ai/api/v1}}")
    await svc.note_modular_verification("https://openrouter.ai/api/v1/models", "fixture", 200, "authentication")
    assert states(await svc.read())["provider"] == "unknown"


@pytest.mark.asyncio
async def test_fresh_missing_agent_database_is_unknown_until_empty_roster_can_be_read(setup):
    svc, _, tmp = setup
    (tmp / "agents.db").unlink()
    assert states(await svc.read())["agent"] == "unknown"
    assert not (tmp / "agents.db").exists()


@pytest.mark.asyncio
async def test_latest_positive_auth_failure_or_later_routed_completion_wins(setup, monkeypatch):
    from datetime import datetime, timezone
    svc, _, tmp = setup
    (tmp / "installed.yaml").write_text("default_provider: openai_realtime")
    (tmp / ".env").write_text("OPENAI_API_KEY=fixture")
    with closing(sqlite3.connect(tmp / "calls.db")) as db, db:
        db.execute("CREATE TABLE call_records(provider_name,outcome,end_time)")
        db.execute("INSERT INTO call_records VALUES('openai_realtime','completed','2026-01-01T00:00:00Z')")
    assert states(await svc.read())["provider"] == "done"
    monkeypatch.setattr(svc, "_now", lambda: datetime(2026, 2, 1, tzinfo=timezone.utc).timestamp())
    svc.record_verification("openai", "fixture", False)
    assert states(await svc.read())["provider"] == "todo"
    with closing(sqlite3.connect(tmp / "calls.db")) as db, db:
        db.execute("INSERT INTO call_records VALUES('openai_realtime','completed','2026-03-01T01:00:00+01:00')")
    assert states(await svc.read())["provider"] == "done"
    with closing(sqlite3.connect(tmp / "calls.db")) as db, db:
        db.execute("DELETE FROM call_records")
    assert states(await svc.read())["provider"] == "done"


@pytest.mark.asyncio
async def test_only_active_agent_override_can_establish_an_alternative_working_route(setup):
    svc, _, tmp = setup
    (tmp / "installed.yaml").write_text("default_provider: primary\nproviders: {primary: {type: openai_realtime}, alternate: {type: deepgram}}")
    with closing(sqlite3.connect(tmp / "agents.db")) as roster, roster:
        roster.execute("ALTER TABLE agents ADD COLUMN provider TEXT")
        roster.execute("INSERT INTO agents VALUES('specialist', 0, 'alternate')")
    with closing(sqlite3.connect(tmp / "calls.db")) as history, history:
        history.execute("CREATE TABLE call_records(provider_name, outcome)")
        history.execute("INSERT INTO call_records VALUES('alternate','completed')")
    assert states(await svc.read())["provider"] == "unknown"
    with closing(sqlite3.connect(tmp / "agents.db")) as roster, roster:
        roster.execute("UPDATE agents SET is_active=1")
    assert states(await svc.read())["provider"] == "done"


@pytest.mark.asyncio
async def test_chat_promotion_and_optional_checklist_track_different_observations(setup, monkeypatch):
    svc, _, _ = setup
    progress = [(False, False)]
    monkeypatch.setattr(svc, "_chat_progress", lambda:progress[0], raising=False)
    result = await svc.read()
    chat = next(row for row in result["items"] if row["id"] == "chat")
    assert (chat["state"], chat["href"], result["show_chat_card"]) == ("todo", "/ava-bot", True)
    svc.dismiss()
    assert (await svc.read())["show_chat_card"]
    progress[0] = (True, True)
    assert states(await svc.read())["chat"] == "done"
    progress[0] = (True, None)
    assert not (await svc.read())["show_chat_card"]
    assert states(await svc.read())["chat"] == "unknown"
    progress[0] = (False, False)
    svc.dismiss("chat")
    svc.dismiss("chat")
    assert not (await svc.read())["show_chat_card"]
    assert states(await svc.read())["chat"] == "todo"


@pytest.mark.asyncio
async def test_explicit_setup_observations_drive_checklist_independently_of_historical_calls(setup, monkeypatch):
    from services import connection_check
    from types import SimpleNamespace
    svc, _, _ = setup
    monkeypatch.setattr(connection_check, "cached_checks", AsyncMock(return_value=[
        SimpleNamespace(id="asterisk_connected", status="unknown"),
        SimpleNamespace(id="dialplan_loaded", status="pass"),
        SimpleNamespace(id="test_call", status="fail"),
    ]))
    facts = states(await svc.read())
    assert facts["pbx"] == "unknown" and facts["dialplan"] == "done"
    assert facts["test_agent"] == "todo" and facts["test_call"] == "unknown"


def release_date(tmp, value):
    path = tmp / "agents.db"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS schema_migrations(version INTEGER PRIMARY KEY, applied_at TEXT)")
        db.execute("INSERT OR REPLACE INTO schema_migrations VALUES(8, ?)", (value,))


@pytest.mark.asyncio
@pytest.mark.parametrize("age,available", [(None, False), (-1, False), (0, True),
                                           (30 * 86400 - 1, True), (30 * 86400, False)])
async def test_only_recent_proven_7x_upgrade_gets_release_card(setup, monkeypatch, age, available):
    from datetime import datetime, timezone
    svc, _, tmp = setup
    now = 1_800_000_000
    monkeypatch.setattr(svc, "_now", lambda: now)
    if age is not None:
        release_date(tmp, datetime.fromtimestamp(now - age, timezone.utc).isoformat())
    card = (await svc.read())["whats_new"]
    assert card["available"] is available and not card["dismissed"]


@pytest.mark.asyncio
async def test_installation_ack_is_independent_of_personal_chat_and_live_checks(setup, monkeypatch):
    from datetime import datetime, timezone
    from types import SimpleNamespace
    from services import connection_check
    svc, _, tmp = setup
    release_date(tmp, datetime.now(timezone.utc).isoformat())
    monkeypatch.setattr(svc, "_needs_chat_link", lambda account: account == "new-user")
    monkeypatch.setattr(connection_check, "cached_checks", AsyncMock(return_value=[
        SimpleNamespace(id=key, status="pass") for key in ("asterisk_connected", "dialplan_loaded", "test_call")
    ]))
    svc.dismiss("checklist")
    svc.dismiss("chat")
    card = (await svc.read("new-user"))["whats_new"]
    assert card == {"available": True, "dismissed": False,
                    "pending": {"agents": True, "asterisk": False, "chat": True}}
    svc.dismiss("agents-reviewed-8.0")
    assert (await svc.read("new-user"))["whats_new"]["pending"]["agents"] is False
    assert (await svc.read("linked-user"))["whats_new"]["pending"]["chat"] is False
    svc.dismiss("whats-new-8.0")
    assert (await svc.read("new-user"))["whats_new"]["dismissed"] is True


def test_personal_chat_hint_uses_only_the_current_named_accounts_active_links(setup):
    svc, _, tmp = setup
    from services.accounts import AccountStore
    from services import chat_links
    store = AccountStore()
    owner = store.create("synthetic-first", "synthetic-setup-password", "admin")
    other = store.create("synthetic-second", "synthetic-setup-password", "admin")
    assert svc._needs_chat_link(owner.id)
    assert not svc._needs_chat_link(None)
    assert not svc._needs_chat_link("legacy:admin")
    assert not svc._needs_chat_link("missing-user")
    with store.transaction() as db:
        db.execute("UPDATE bot_install SET enabled=1, generation=1 WHERE id=1")
        chat_links.bind_verified(db, "telegram", "synthetic-channel", 1)
        binding = db.execute("SELECT binding FROM chat_installations WHERE channel='telegram'").fetchone()[0]
        db.execute("INSERT INTO chat_links(id,account_id,channel,external_id,linked_at,installation_binding) VALUES(?,?,?,?,?,?)",
                   ("test-id",owner.id,"telegram","synthetic-reader",123,binding))
    assert not svc._needs_chat_link(owner.id)
    assert svc._needs_chat_link(other.id)
    with store.transaction() as db:
        db.execute("DELETE FROM chat_links WHERE account_id=?", (owner.id,))
    assert svc._needs_chat_link(owner.id)


@pytest.mark.parametrize("item", ["whats-new-8.0", "agents-reviewed-8.0"])
def test_release_dismissal_preserves_home_admin_authority(setup, item):
    from api import alerts as routes
    app = FastAPI(dependencies=[Depends(enforce)])
    app.include_router(routes.router, prefix='/api')
    actor = [Principal('user', 'viewer', 'viewer', frozenset({'config.read'}), False)]
    app.dependency_overrides[get_principal] = lambda: actor[0]
    with TestClient(app) as client:
        assert client.post('/api/home/checklist/dismiss', params={"item":item}).status_code == 403
        actor[0] = Principal('user', 'admin', 'admin', frozenset({'config.read'}), True)
        assert client.post('/api/home/checklist/dismiss', params={"item":item}).status_code == 200


def test_home_dismissal_read_performs_no_ddl_or_filesystem_creation(setup):
    from services.alerts import _path
    svc, _, _ = setup
    assert not _path().exists()
    assert svc._home_dismissals() == set()
    assert not _path().exists()
    svc.dismiss("chat")
    with closing(sqlite3.connect(_path())) as db:
        before = db.execute("PRAGMA schema_version").fetchone()
    assert svc._home_dismissals() == {"chat"}
    with closing(sqlite3.connect(_path())) as db:
        assert db.execute("PRAGMA schema_version").fetchone() == before


def test_checking_for_a_completed_call_only_creates_storage_with_evidence(setup):
    from services.alerts import _path
    svc, _, _ = setup
    assert not _path().exists()
    assert svc._completed(None, None) == (False, None)
    assert not _path().exists()
    svc.dismiss("chat")
    with closing(sqlite3.connect(_path())) as db:
        schema = db.execute("PRAGMA schema_version").fetchone()
    assert svc._completed("local", None) == (False, None)
    with closing(sqlite3.connect(_path())) as db:
        assert db.execute("PRAGMA schema_version").fetchone() == schema

@pytest.mark.asyncio
async def test_evon_inference_receipt_belongs_to_configured_credential(setup):
    svc, _, tmp = setup
    (tmp / "installed.yaml").write_text(
        "default_provider: desk_llm\nproviders:\n  desk_llm:\n"
        "    type: openai\n    chat_base_url: https://api.vachana.ai/v1\n    api_key_env: GNANI_API_KEY\n"
    )
    (tmp / ".env").write_text("GNANI_API_KEY=fixture-key")
    await svc.note_modular_verification("https://api.vachana.ai/v1/chat/completions", "fixture-key", 200, "inference")
    assert states(await svc.read())["provider"] == "done"
    (tmp / ".env").write_text("GNANI_API_KEY=changed-key")
    assert states(await svc.read())["provider"] == "unknown"
