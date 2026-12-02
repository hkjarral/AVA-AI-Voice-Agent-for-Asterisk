"""One optional package: captured harness intent, readiness and retry behavior."""
from contextlib import closing
import fcntl
import json
import os

from fastapi import Depends, FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from services import agent_readiness, bot_control, chat_links, host_network_check, update_preflight
from services.accounts import AccountStore
from services.principal import Principal, get_principal
from services.route_policy import enforce

# The agent_install table as Core's agent slice creates it (schema v44).
AGENT_INSTALL = """CREATE TABLE IF NOT EXISTS agent_install(
    id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL DEFAULT 0, first_bootstrapped_at REAL,
    last_seen_at REAL, health TEXT, api_version INTEGER, install_failure TEXT, generation INTEGER NOT NULL DEFAULT 0)"""


@pytest.fixture
def site(tmp_path, monkeypatch):
    import auth
    from api import chat, system
    root = tmp_path / "admin"
    root.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(root))
    monkeypatch.setenv("AVA_AGENT_PEER_IP", "172.31.248.3")
    monkeypatch.setattr(auth, "USERS_PATH", str(tmp_path / "users.json"))
    store = AccountStore()
    admin = store.create("jane.doe", "fixture-password", "admin", ())
    with store.transaction() as db:
        db.execute(AGENT_INSTALL)
        db.execute("INSERT OR IGNORE INTO agent_install(id) VALUES(1)")
    actor = Principal("user", admin.id, admin.username, frozenset(admin.capabilities), True)
    app = FastAPI(dependencies=[Depends(enforce)])
    app.include_router(chat.router, prefix="/api/chat")
    app.include_router(chat.summary_router, prefix="/api/ava-bot")
    app.dependency_overrides[get_principal] = lambda: actor
    runs = []

    def runner(host, *, env, command, timeout_sec):
        runs.append(command)
        script = "repair" if "--repair-harness" in command else "enable" if "--enable-harness" in command else "optional-bot.sh"
        return outcomes.get(script, (0, "ok"))

    outcomes = {}
    monkeypatch.setattr(system, "_project_host_root_from_admin_ui_container", lambda: "/synthetic")
    monkeypatch.setattr(system, "_run_updater_ephemeral", runner)
    monkeypatch.setattr(host_network_check, "check", lambda *a, **k: {"findings": []})
    monkeypatch.setattr(update_preflight, "check", lambda host, services=(): {})
    monkeypatch.setattr(bot_control, "_spawn", lambda function: function())
    return TestClient(app), store, runs, outcomes


def agent(client):
    return client.get("/api/ava-bot/summary").json()["agent"]


def bootstrap(store, *, at=None, health="bootstrapped", version=1):
    at = bot_control._now() if at is None else at
    with store.transaction() as db:
        db.execute("""UPDATE agent_install SET first_bootstrapped_at=coalesce(first_bootstrapped_at,?),last_seen_at=?,
            health=?,api_version=?,install_failure=NULL,generation=generation+1 WHERE id=1""", (at, at, health, version))


def capture(store, *, installed=True, enabled='true', tools=True):
    from services import optional_migrations
    intent={'bot':{'installed':True,'running':True,'disabled':False},
            'agent':{'installed':installed,'running':installed,'disabled':enabled=='false'},
            'AVA_AGENT_ENABLED':enabled,'tools_enabled':tools}
    with store.transaction() as db:
        op=optional_migrations.begin(db,kind='initialize',direction='forward',source='none',
             destination='/var/lib/ava-bot/harness',install_id='synthetic',authoritative='none',
             manifest_sha256=None,intent=intent)
        optional_migrations.complete(db,op['id'],optional_migrations.marker(op))


def test_install_starts_one_package_without_implicitly_opting_in_harness(site):
    client,store,runs,_=site
    assert client.post('/api/chat/bot/retry',json={}).json()=={'status':'started'}
    assert runs==['exec bash "$PROJECT_ROOT/scripts/optional-bot.sh"']
    assert agent(client)['status']=='not_installed'


def test_healthy_channels_repair_stale_enabled_harness(site):
    client,store,runs,_=site
    capture(store);bot_control.control({'op':'handshake','api_version':2})
    assert client.post('/api/chat/bot/retry',json={}).json()=={'status':'started'}
    assert runs==['exec bash "$PROJECT_ROOT/scripts/optional-bot.sh" --repair-harness']
    bootstrap(store);runs.clear()
    assert client.post('/api/chat/bot/retry',json={}).json()=={'status':'running'}
    assert runs==[]


@pytest.mark.parametrize('installed,enabled',[(False,'true'),(True,'false')])
def test_disabled_or_bot_only_harness_never_repairs(site,installed,enabled):
    client,store,runs,_=site
    capture(store,installed=installed,enabled=enabled)
    bot_control.control({'op':'handshake','api_version':2})
    assert client.post('/api/chat/bot/retry',json={}).json()=={'status':'running'}
    assert runs==[]


def test_explicit_lane_install_runs_enable_and_retry_alias_runs_repair(site):
    _,store,runs,_=site
    capture(store)
    assert bot_control.start_agent_install()=='installing'
    assert runs==['exec bash "$PROJECT_ROOT/scripts/optional-bot.sh" --enable-harness']
    runs.clear();bot_control.control({'op':'handshake','api_version':2})
    bot_control.retry_agent_install()
    assert runs==['exec bash "$PROJECT_ROOT/scripts/optional-bot.sh" --repair-harness']


def test_bot_failure_does_not_start_a_separate_agent(site):
    client,_,runs,outcomes=site
    outcomes['optional-bot.sh']=(1,'private output')
    assert client.post('/api/chat/bot/retry',json={}).status_code==503
    assert runs==['exec bash "$PROJECT_ROOT/scripts/optional-bot.sh"']


def test_missing_preceding_definition_refusal_explains_retained_services(site):
    client,_,runs,outcomes=site
    outcomes['optional-bot.sh']=(5,'refused: preceding definition not retained')
    response=client.post('/api/chat/bot/retry',json={})
    assert response.status_code==503
    assert 'did not change AVA Bot' in response.json()['detail']
    assert 'UPGRADE_8.md' in response.json()['detail']
    assert len(runs)==1


def test_detected_host_cause_stops_before_the_script(site,monkeypatch):
    client,_,runs,_=site
    monkeypatch.setattr(host_network_check,'check',lambda *a,**k:{'findings':[{'code':'freepbx_firewall_blocks_bridge'}]})
    assert client.post('/api/chat/bot/retry',json={}).status_code==503
    assert runs==[]


def test_stale_storage_marker_names_recovery(site,monkeypatch):
    client,_,runs,_=site
    monkeypatch.setattr(host_network_check,'check',lambda *a,**k:{'findings':[{'code':'storage_marker_stale'}]})
    response=client.post('/api/chat/bot/retry',json={})
    assert response.status_code==503 and '--prepare-external-storage' in response.json()['detail']
    assert runs==[]


def test_capacity_refusal_targets_one_package(site,monkeypatch):
    client,_,runs,_=site;seen=[]
    def refuse(host,services=()):
        seen.append(list(services))
        raise HTTPException(409,'This server has 900 MiB of memory available.')
    monkeypatch.setattr(update_preflight,'check',refuse)
    response=client.post('/api/chat/bot/retry',json={})
    assert seen==[['ava_bot']] and runs==[]
    assert '900 MiB' in response.json()['detail']


def test_installing_offline_and_incompatible_states(site):
    client, store, _, _ = site
    root = os.environ["AAVA_ADMIN_STATE_DIR"]
    fd = os.open(os.path.join(root, "optional-bot-retry.lock"), os.O_CREAT | os.O_WRONLY, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        assert agent(client)["status"] == "installing"
        assert bot_control.start_agent_install() == "installing"
        with pytest.raises(bot_control.Stale):
            bot_control.retry_agent_install()
    finally:
        os.close(fd)
    bootstrap(store, at=bot_control._now() - bot_control.AGENT_HEALTH_SECONDS - 1)
    assert agent(client)["status"] == "offline"
    bootstrap(store, version=2)
    assert agent(client)["status"] == "offline"


def test_without_the_agent_wired_the_install_is_bot_only(site, monkeypatch):
    client, _, runs, _ = site
    monkeypatch.delenv("AVA_AGENT_PEER_IP")
    assert client.post("/api/chat/bot/retry", json={}).json() == {"status": "started"}
    assert runs == ['exec bash "$PROJECT_ROOT/scripts/optional-bot.sh"']
    assert agent(client)["status"] == "unavailable"


def test_core_without_agent_tables_degrades_quietly(site):
    client, store, runs, _ = site
    with store.transaction() as db:
        db.execute("DROP TABLE agent_install")
    assert agent(client)["status"] == "not_installed"
    assert client.post("/api/chat/bot/retry", json={}).status_code == 200


def test_readiness_probe_waits_for_a_newer_compatible_bootstrap(site, capsys):
    _, store, _, _ = site
    assert agent_readiness.main(["--generation"]) == 0
    before = int(capsys.readouterr().out)
    assert agent_readiness.main(["--after", str(before)]) == agent_readiness.WAITING
    bootstrap(store, health="incompatible", version=2)
    assert agent_readiness.main(["--after", str(before)]) == agent_readiness.INCOMPATIBLE
    bootstrap(store)
    assert agent_readiness.main(["--after", str(before)]) == agent_readiness.READY
    assert agent_readiness.main(["--after", "x"]) == 2


def test_readiness_probe_without_state_waits(tmp_path, monkeypatch):
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(tmp_path / "absent"))
    assert agent_readiness.generation() == 0
    assert agent_readiness.state_after(0) == agent_readiness.WAITING


def test_update_refresh_outcomes_are_recorded_per_service(site):
    import io
    from services import optional_install_record
    client, *_ = site
    summary = lambda: client.get("/api/ava-bot/summary").json()
    assert optional_install_record.main(["agent", "1"], io.StringIO("AVA agent did not report ready within 90 seconds.")) == 0
    assert summary()["agent"]["install_error_detail"] == "AVA agent did not report ready within 90 seconds."
    assert summary()["connection"]["install_error"] is None
    assert optional_install_record.main(["bot", "1"], io.StringIO("#5 ERROR: failed to solve: exit 2")) == 0
    assert summary()["connection"]["install_error_detail"] == "The bot image could not be built on this server."
    optional_install_record.main(["agent", "0"], io.StringIO("AVA agent started."))
    optional_install_record.main(["bot", "0"], io.StringIO("AVA Bot started."))
    assert summary()["agent"]["install_error"] is None and summary()["connection"]["install_error"] is None
    assert optional_install_record.main(["engine", "0"], io.StringIO("")) == 2

@pytest.mark.parametrize('payload,called,status', [({},'start_install','started'),({'enable_harness':False},'start_install','started'),({'enable_harness':True},'start_agent_install','installing')])
def test_admin_retry_explicit_intent_dispatch(site,monkeypatch,payload,called,status):
    client,_,_,_=site
    calls=[]
    monkeypatch.setattr(bot_control,'start_install',lambda: calls.append('start_install') or {'status':'started'})
    monkeypatch.setattr(bot_control,'start_agent_install',lambda: calls.append('start_agent_install') or 'installing')
    assert client.post('/api/chat/bot/retry',json=payload).json()=={'status':status}
    assert calls==[called]


@pytest.mark.parametrize('value',['true',1,None,[],{}])
def test_admin_lane_opt_in_rejects_non_booleans(site,value):
    client,_,runs,_=site
    assert client.post('/api/chat/bot/retry',json={'enable_harness':value}).status_code==422
    assert runs==[]


@pytest.mark.parametrize('installed,enabled,lane',[(True,'true','enabled'),(False,'true','off'),(True,'false','off')])
def test_summary_lane_uses_committed_intent_not_tools_or_heartbeat(site,installed,enabled,lane):
    client,store,_,_=site
    capture(store,installed=installed,enabled=enabled,tools=False)
    assert agent(client)['lane']==lane
    bootstrap(store,at=1)
    assert agent(client)['lane']==lane


def test_summary_lane_without_committed_intent_is_unknown(site):
    client,_,_,_=site
    assert agent(client)['lane']=='unknown'


@pytest.mark.parametrize('intent',['{','{}','null','{"agent":{"installed":"yes"}}'])
def test_summary_malformed_intent_does_not_claim_off(site,monkeypatch,intent):
    client,store,_,_=site
    capture(store)
    with store.transaction() as db:
        db.execute('UPDATE optional_migrations SET intent_json=?',(intent,))
    assert agent(client)['lane']=='unknown'


def test_opt_in_audits_request_with_named_actor(site,monkeypatch):
    from services import account_audit
    client,store,_,_=site
    monkeypatch.setattr(account_audit,'deliver_after_write',lambda store: None)
    monkeypatch.setattr(bot_control,'start_agent_install',lambda: 'installing')
    assert client.post('/api/chat/bot/retry',json={'enable_harness':True}).json()=={'status':'installing'}
    with store.transaction() as db:
        audit=db.execute("SELECT actor,target,summary,changes FROM account_audit WHERE target='ava_bot'").fetchall()
    assert len(audit)==1
    assert audit[0]['actor'] and audit[0]['summary']=='Requested AVA Bot agent lane activation'
    assert json.loads(audit[0]['changes'])==[{'path':'agent_lane','before':'unchanged','after':'installing'}]


def test_opt_in_remains_named_admin_session_only(site,monkeypatch):
    client,_,runs,_=site
    client.app.dependency_overrides[get_principal]=lambda: Principal('token','synthetic','fixture',frozenset({'config.approve'}),True)
    assert client.post('/api/chat/bot/retry',json={'enable_harness':True}).status_code==403
    assert runs==[]

@pytest.mark.parametrize('failure,code',[(bot_control.Stale(),409),(bot_control.PackageUnavailable(1,'synthetic refusal'),503)])
def test_explicit_opt_in_preserves_retry_error_mapping(site,monkeypatch,failure,code):
    client,_,_,_=site
    def refuse():
        raise failure
    monkeypatch.setattr(bot_control,'start_agent_install',refuse)
    assert client.post('/api/chat/bot/retry',json={'enable_harness':True}).status_code==code


def test_summary_lane_uses_latest_committed_intent_while_a_new_operation_is_open(site):
    from services import optional_migrations
    client,store,_,_=site
    capture(store,installed=False)
    with store.transaction() as db:
        intent={'agent':{'installed':True},'AVA_AGENT_ENABLED':'true','tools_enabled':False}
        optional_migrations.begin(db,kind='initialize',direction='forward',source='none',destination='/var/lib/ava-bot/harness',
                                  install_id='synthetic',authoritative='none',manifest_sha256=None,intent=intent)
    assert agent(client)['lane']=='off'
    with store.transaction() as db:
        db.execute("UPDATE optional_migrations SET state='failed' WHERE state='started'")
    assert agent(client)['lane']=='enabled'


@pytest.mark.parametrize('diagnostic',[
    {'reason':'clock_moved_back','resume_at':200},
    {'reason':'health_time_missing','repair':'validated_marker'},
    {'reason':'health_time_corrupt','repair':'private_backup'},
])
def test_typed_channel_pause_cannot_recreate_package_through_harness_repair(site,monkeypatch,diagnostic):
    from services import bot_clock_status
    _,store,runs,_=site
    capture(store,installed=True,enabled='true')
    bot_control.control({'op':'handshake','api_version':2})
    bootstrap(store,at=bot_control._now()-120)
    with store.transaction() as db:
        before=[tuple(r) for r in db.execute('SELECT * FROM bot_install')]
    monkeypatch.setattr(bot_clock_status,'read',lambda *a,**kw:diagnostic)
    with pytest.raises(HTTPException) as refusal:
        bot_control.retry_agent_install()
    assert refusal.value.status_code==409 and runs==[]
    with store.transaction() as db:
        assert [tuple(r) for r in db.execute('SELECT * FROM bot_install')]==before


def test_unavailable_local_status_does_not_block_legitimate_explicit_repair(site,monkeypatch):
    from services import bot_clock_status
    _,store,runs,_=site
    capture(store,installed=True,enabled='true')
    bot_control.control({'op':'handshake','api_version':2})
    bootstrap(store,at=bot_control._now()-120)
    monkeypatch.setattr(bot_clock_status,'read',lambda *a,**kw:bot_clock_status.UNAVAILABLE)
    assert bot_control.retry_agent_install()['status']=='started'
    assert len(runs)==1 and '--repair-harness' in runs[0]


def test_readiness_reads_during_typed_pause_do_not_run_installer(site,monkeypatch):
    from services import bot_clock_status
    client,store,runs,_=site
    capture(store,installed=True,enabled='true')
    bot_control.control({'op':'handshake','api_version':2})
    bootstrap(store,at=bot_control._now()-120)
    monkeypatch.setattr(bot_clock_status,'read',lambda *a,**kw:{'reason':'clock_moved_back','resume_at':200})
    for _ in range(3):
        assert client.get('/api/ava-bot/summary').json()['connection']['status']=='not_ready'
        bot_control.home_progress()
    assert runs==[]
