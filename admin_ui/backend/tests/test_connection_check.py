"""The connection report distinguishes observed state, unknown scope and inactive transports."""
import asyncio
from unittest.mock import AsyncMock

import pytest


@pytest.fixture
def probes(monkeypatch):
    from services import connection_check as svc

    for name in ("host", "ports", "ari", "engine", "setup", "call_history"):
        monkeypatch.setattr(svc, "_" + name, AsyncMock(return_value={}))
    return svc


@pytest.mark.asyncio
async def test_failures_and_timeouts_do_not_mask_independent_results(probes, monkeypatch):
    svc = probes
    stopped = asyncio.Event()

    async def stalled():
        try:
            await asyncio.Future()
        finally:
            stopped.set()

    monkeypatch.setattr(svc, "_timeout", .035)
    monkeypatch.setattr(svc, "_engine", stalled)
    svc._host.side_effect = PermissionError("private fixture")
    svc._ari.return_value = {"ari_reachable": True, "ari_login": False}
    report = await asyncio.wait_for(svc.report(), .5)
    rows = {row.id: row for row in report.checks}
    assert stopped.is_set()
    assert rows["ari_reachable"].status == "pass" and rows["ari_login"].status == "fail"
    for name in ("docker_socket_group", "audiosocket_listening", "app_registered", "setup_journal", "test_call"):
        assert rows[name].status == "unknown"
    assert all(row.fix for row in rows.values() if row.status in {"fail", "warn"})
    assert "private fixture" not in report.model_dump_json()


@pytest.mark.asyncio
async def test_idle_udp_requires_observed_socket_and_independent_path_proof(probes):
    svc = probes
    svc._engine.return_value = {"transport": "externalmedia", "bind_health": "all"}
    svc._ports.return_value = {"rtp": (19000, 19005), "health": (15123, None)}
    svc._setup.return_value = svc.SetupFacts(dialplan_loaded=True, journal="interrupted", test_call=True)
    result = await svc.report()
    rows = {r.id: r for r in result.checks}
    assert rows["audiosocket_listening"].status == "not_applicable"
    assert rows["rtp_listening"].status == rows["rtp_from_asterisk"].status == "unknown"
    assert rows["dialplan_loaded"].status == rows["test_call"].status == "pass"
    assert rows["setup_journal"].status == "warn"
    assert rows["bind_health"].status == "warn" and rows["bind_health"].fix
    assert [(p.id, p.port, p.end_port) for p in result.ports if p.id == "rtp"] == [("rtp", 19000, 19005)]
    svc._engine.return_value["rtp_listening"] = True
    rows = {r.id: r for r in await svc.run_checks()}
    assert rows["rtp_listening"].status == "pass" and rows["rtp_from_asterisk"].status == "unknown"


@pytest.mark.asyncio
async def test_project_only_recognized_evidence(probes):
    svc = probes
    svc._ari.return_value = {"ari_login": "private-value", "app_registered": 1}
    svc._engine.return_value = {"transport": "private-name", "bind_admin": "private-value"}
    svc._ports.return_value = {"admin": ("private-value", None), "private-name": (42, None)}
    report = await svc.report()
    assert {row.status for row in report.checks} == {"unknown"}
    assert "private" not in report.model_dump_json()
    assert not report.ports


def test_mounted_report_and_tool_share_list(probes, monkeypatch):
    from api import system
    from assistant.tools.system import system_health, NoArgs
    from services import alerts
    from services.principal import Principal, get_principal
    from fastapi import Depends, FastAPI
    from services.route_policy import enforce
    from fastapi.testclient import TestClient

    svc = probes
    actor = Principal("user", "synthetic", "viewer", frozenset({"config.read"}), False)
    svc._ari.return_value = {"ari_login": True}
    app = FastAPI()
    app.include_router(system.router, prefix="/api/system", dependencies=[Depends(enforce)])
    app.dependency_overrides[get_principal] = lambda: actor
    from api import live_status
    monkeypatch.setattr(live_status, "get_live_status", AsyncMock(return_value={}))
    monkeypatch.setattr(alerts, "list_alerts", AsyncMock(return_value=[]))
    response = TestClient(app).get("/api/system/connection-check")
    assert response.status_code == 200
    got = asyncio.run(system_health(actor, NoArgs()))
    assert response.json()["checks"] == got["checks"]
    actor = Principal("user", "synthetic", "limited", frozenset({"calls.read"}), False)
    assert TestClient(app).get("/api/system/connection-check").status_code == 403


@pytest.mark.asyncio
@pytest.mark.parametrize(("http_status", "info", "apps", "reach", "auth", "registered"), [
    (401, {}, [], None, False, None),
    (403, {}, [], None, None, None),
    (200, {"system": {"version":"synthetic"}}, [], True, True, False),
    (200, {"system": {"version":"synthetic"}}, [{"name":"echo"}], True, True, True),
    (200, {"bad": "private"}, [{"bad":"private"}], None, None, None),
    (302, {}, [], None, None, None),
])
async def test_real_ari_probe_distinguishes_http_auth_and_complete_app_list(monkeypatch, http_status, info, apps, reach, auth, registered):
    from services import connection_check as svc
    from api import system
    import httpx
    requests = []
    def upstream(req):
        requests.append((req.url.host, req.url.path))
        return httpx.Response(http_status, json=(apps if req.url.path.endswith("/applications") else info),
                              headers={"location": "https://unused.invalid"})
    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(upstream), **kw))
    monkeypatch.setattr(system, "_ari_env_settings", lambda: dict(host="fixture.invalid", scheme="https", port=443, username="synthetic", password="invented", ssl_verify=True))
    monkeypatch.setattr(system, "_resolve_app_name", lambda:"echo")
    got = await svc._ari()
    assert (got.get("ari_reachable"), got.get("ari_login"), got.get("app_registered")) == (reach, auth, registered)
    assert {host for host,path in requests} == {"fixture.invalid"}
    assert "invented" not in str(got) and "echo" not in str(got)


def test_malformed_or_backwards_rtp_range_is_unknown():
    from services.connection_check import _range
    assert _range("18080:invalid") == (None, None)
    assert _range("19000:18000") == (None, None)


@pytest.mark.asyncio
async def test_local_listener_requires_fresh_service_report(monkeypatch):
    from services import connection_check as svc
    from api import live_status
    data={"components":{"local_ai_server":{"source":"push","publisher":"local_ai_server","freshness":"fresh",
                "details":{"listener":{"scope":"specific","port":8777,"raw":"private"}}}}}
    monkeypatch.setattr(live_status.status_hub, "snapshot", AsyncMock(return_value=data))
    assert await svc._local_listener() == {"bind_local_ai":"specific","port":8777}
    data["components"]["local_ai_server"]["freshness"] = "stale"
    assert await svc._local_listener() == {}


@pytest.mark.asyncio
async def test_same_host_media_binding_on_a_non_loopback_interface_warns(probes):
    svc = probes
    svc._engine.return_value = {"transport":"audiosocket", "bind_audiosocket":"specific", "pbx_loopback": True}
    rows = {r.id:r for r in await svc.run_checks()}
    assert rows["bind_audiosocket"].status == "warn"
    svc._engine.return_value["pbx_loopback"] = False
    assert next(r for r in await svc.run_checks() if r.id == "bind_audiosocket").status == "pass"


@pytest.mark.asyncio
async def test_all_negative_observations_have_a_remedy(probes):
    svc = probes
    svc._setup.return_value = svc.SetupFacts(dialplan_present=False, dialplan_loaded=False, dialplan_current=False,
                                            test_call=False, journal="open", audiosocket_from_asterisk=False,
                                            rtp_from_asterisk=False)
    svc._host.return_value = {"docker_socket_group":False, "media_permissions":False, "selinux":"enforcing"}
    svc._ari.return_value = {"ari_reachable":False, "ari_login":False, "app_registered":False}
    svc._engine.return_value = {"asterisk_connected":False, "rtp_listening":False, "audiosocket_listening":False}
    rows = [r for r in await svc.run_checks() if r.status in ("fail","warn")]
    assert len(rows) >= 15 and all(r.fix.strip() for r in rows)


def test_mount_probe_uses_socket_group_membership_and_setgid_directory_mode(monkeypatch, tmp_path):
    from types import SimpleNamespace as NS
    import stat
    import psutil
    from services import connection_check as svc

    mounts = {"/var/run/docker.sock": NS(st_mode=stat.S_IFSOCK | 0o660, st_gid=425),
              "/mnt/asterisk_media/ai-generated": NS(st_mode=stat.S_IFDIR | 0o2775, st_gid=811)}
    env = {"ASTERISK_GID": "811", "UVICORN_PORT": "3003"}
    groups = [425]
    monkeypatch.setattr(svc, "os", NS(stat=mounts.__getitem__, getegid=lambda: 200,
                                      getgroups=lambda: groups, access=lambda *args:True,
                                      W_OK=2, environ=env, getenv=env.get))
    enforce = tmp_path / "enforce"
    enforce.write_bytes(b"0")
    monkeypatch.setattr(svc, "Path", lambda name: enforce)
    conn = NS(status=psutil.CONN_LISTEN, laddr=NS(ip="127.0.0.1",port=3003))
    monkeypatch.setattr(psutil, "Process", lambda:NS(net_connections=lambda **kw:[conn]))
    got = svc._read_host()
    assert got == {"selinux":"permissive","bind_admin":"loopback","docker_socket_group":True,"media_permissions":True}
    groups.clear()
    mounts["/mnt/asterisk_media/ai-generated"].st_mode = stat.S_IFDIR | 0o775
    enforce.unlink()
    got = svc._read_host()
    assert got["docker_socket_group"] is got["media_permissions"] is False and "selinux" not in got


@pytest.mark.asyncio
async def test_refused_ari_listener_reports_a_failure_without_guessing_auth(monkeypatch):
    import httpx
    from api import system
    from services import connection_check as svc
    async def refused(*args, **kwargs):
        raise httpx.ConnectError("fixture") from ConnectionRefusedError()
    monkeypatch.setattr(svc, "_read_json", refused)
    monkeypatch.setattr(system, "_ari_env_settings", lambda: dict(host="fixture.invalid", scheme="http",
                        port=8088, username="example", password="example", ssl_verify=True))
    monkeypatch.setattr(system, "_resolve_app_name", lambda: "fixture")
    assert await svc._ari() == {"ari_reachable": False}


@pytest.mark.asyncio
async def test_home_checks_return_immediately_and_coalesce_cold_and_expired_refreshes(monkeypatch):
    from services import connection_check as svc
    now, runs, gates = [0.0], [], [asyncio.Event(), asyncio.Event()]
    async def slow():
        idx = len(runs)
        runs.append(idx)
        await gates[idx].wait()
        return [svc.Check(id="test_call", title="Test", status="pass", detail="Reached.", fix="", source="PBX")]
    monkeypatch.setattr(svc, "run_checks", slow)
    monkeypatch.setattr(svc, "_cache_clock", lambda: now[0])
    async def pair():
        return await asyncio.wait_for(asyncio.gather(svc.cached_checks(), svc.cached_checks()), .2)
    pending = await pair()
    assert all(rows and rows[0].status == "unknown" and "running" in rows[0].detail.lower() for rows in pending)
    assert runs == [0]
    gates[0].set()
    await asyncio.sleep(0)
    last = await svc.cached_checks()
    assert last[0].status == "pass"
    now[0] = 15
    assert await pair() == [last, last]
    now[0] = 74.99
    assert await pair() == [last, last]
    now[0] = 75.01
    pending = await pair()
    assert all(rows and rows[0].status == "unknown" and "running" in rows[0].detail.lower() for rows in pending)
    assert runs == [0, 1]
    gates[1].set()
    await asyncio.sleep(0)
    assert (await svc.cached_checks())[0].status == "pass"
    await svc.stop_cached_checks()


@pytest.mark.asyncio
async def test_real_loopback_refusal_survives_httpx_wrapping(monkeypatch):
    import socket
    from api import system
    from services import connection_check as svc

    with socket.socket() as reserved:
        reserved.bind(("127.0.0.1", 0))
        port = reserved.getsockname()[1]
    monkeypatch.setattr(system, "_ari_env_settings", lambda: {
        "host":"127.0.0.1", "port":port, "scheme":"http",
        "username":"", "password":"", "ssl_verify":True,
    })
    monkeypatch.setattr(system, "_resolve_app_name", lambda:"fixture")
    assert await svc._ari() == {"ari_reachable": False}


@pytest.mark.asyncio
async def test_older_engine_image_gives_operator_a_specific_knowledge_fix(monkeypatch):
    from unittest.mock import AsyncMock
    from services import connection_check
    for probe in ("_host", "_ari", "_setup", "_ports", "_local_listener", "_hosted_knowledge"):
        monkeypatch.setattr(connection_check, probe, AsyncMock(return_value={}))
    monkeypatch.setattr(connection_check, "_engine", AsyncMock(return_value={"knowledge_rebuild_required": True}))
    monkeypatch.setattr(connection_check, "_hosted_knowledge", AsyncMock(return_value={"granted": 1}))
    report = await connection_check.report()
    check = next(item for item in report.checks if item.id == "knowledge_engine_image")
    assert check.status == "warn" and "Calls can continue" in check.detail
    assert "docker compose up -d --build ai_engine" in check.fix


@pytest.mark.asyncio
@pytest.mark.parametrize('granted,hosted',[(0,0),(1,0),(2,1)])
async def test_reference_rebuild_home_check_is_grant_aware_and_explains_hosted_boundary(monkeypatch,granted,hosted):
    from unittest.mock import AsyncMock
    from services import connection_check
    for probe in ('_host','_ari','_setup','_ports','_local_listener'):
        monkeypatch.setattr(connection_check,probe,AsyncMock(return_value={}))
    monkeypatch.setattr(connection_check,'_engine',AsyncMock(return_value={'knowledge_rebuild_required':True}))
    monkeypatch.setattr(connection_check,'_hosted_knowledge',AsyncMock(return_value={'granted':granted,'assigned':hosted,'missing':hosted}))
    checks=(await connection_check.report()).checks
    rows=[row for row in checks if row.id=='knowledge_engine_image']
    assert bool(rows)==bool(granted)
    if rows:
        assert 'reference notes are unavailable' in rows[0].detail
        assert 'docker compose up -d --build ai_engine' in rows[0].fix
        assert ('dashboard-owned' in rows[0].detail)==bool(hosted)


def test_active_saved_knowledge_grants_include_normal_and_hosted_agents_only(tmp_path,monkeypatch):
    import sqlite3,json
    from services import knowledge_agents
    path=tmp_path/'agents.db';monkeypatch.setenv('AGENTS_DB_PATH',str(path))
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE agents(provider TEXT,prompt TEXT,tool_configs_json TEXT,is_active INTEGER)')
        for provider,prompt,folders,active in [('local','persona',['Desk'],1),('hosted','',['Desk'],1),('local','persona',[],1),('local','persona',['Desk'],0)]:
            db.execute('INSERT INTO agents VALUES(?,?,?,?)',(provider,prompt,json.dumps({'search_knowledge':{'folders':folders}}),active))
    monkeypatch.setattr(knowledge_agents,'provider_blocks',lambda:{'hosted':{'type':'elevenlabs_agent'}})
    assert knowledge_agents.hosted_knowledge_counts()=={'granted':2,'assigned':1,'missing':1}


@pytest.mark.asyncio
async def test_existing_home_health_api_retains_the_granted_reference_warning(monkeypatch):
    import httpx
    from fastapi import FastAPI
    from api.v1 import router
    from api import live_status
    from services import connection_check,alerts
    from services.principal import Principal,get_principal
    from unittest.mock import AsyncMock
    from src.knowledge.mount import ENGINE_REBUILD_FIX
    row=connection_check.Check(id='knowledge_engine_image',title='Knowledge during calls',status='warn',detail='The Agent’s reference notes are unavailable.',fix=ENGINE_REBUILD_FIX,source='Engine')
    monkeypatch.setattr(connection_check,'run_checks',AsyncMock(return_value=[row]))
    monkeypatch.setattr(live_status,'get_live_status',AsyncMock(return_value={'summary':{'state':'ready'},'components':{'ai_engine':{'state':'ready'}}}))
    monkeypatch.setattr(alerts,'list_alerts',AsyncMock(return_value=[]))
    app=FastAPI();app.include_router(router,prefix='/api/v1');app.dependency_overrides[get_principal]=lambda:Principal('user','fixture','Viewer',frozenset({'config.read'}),False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://fixture') as client:
        reply=await client.get('/api/v1/health')
    assert reply.status_code==200 and reply.json()['checks']==[row.model_dump()]


@pytest.mark.asyncio
async def test_timed_out_worker_is_not_relaunched_by_subsequent_checks(monkeypatch):
    from services import connection_check as svc
    import threading
    release = threading.Event()
    started = []
    def blocked_read():
        started.append(True)
        release.wait(2)
        return {"observed": True}
    monkeypatch.setattr(svc, "_read_host", blocked_read)
    monkeypatch.setattr(svc, "_timeout", .01)
    try:
        for _ in range(5):
            assert await svc._bounded(svc._host) == {}
        assert len(started) == 1
    finally:
        release.set()
        await svc.stop_cached_checks()


@pytest.mark.asyncio
async def test_connection_check_route_shares_one_inflight_report(monkeypatch):
    from api import system
    from services import connection_check as svc
    for name in ('_host','_ari','_engine','_setup','_ports','_local_listener','_call_history','_hosted_knowledge'):
        monkeypatch.setattr(svc, name, AsyncMock(return_value={}))
    async def slow_engine():
        await asyncio.sleep(.02)
        return {}
    svc._engine.side_effect = slow_engine
    try:
        reports = await asyncio.gather(*(system.connection_check_response(None) for _ in range(5)))
        assert svc._engine.await_count == 1
        assert all(isinstance(result, svc.Report) for result in reports)
        await system.connection_check_response(None)
        assert svc._engine.await_count == 2  # Explicit retry observes a fresh report.
    finally:
        await svc.stop_cached_checks()


@pytest.mark.asyncio
async def test_cold_and_failed_cached_checks_report_pending_or_error_not_empty(monkeypatch):
    from services import connection_check as svc
    gate = asyncio.Event()
    async def failed():
        await gate.wait()
        raise OSError('synthetic private failure')
    monkeypatch.setattr(svc, 'run_checks', failed)
    try:
        pending = await svc.cached_checks()
        assert pending and pending[0].status == 'unknown'
        assert 'running' in pending[0].detail.lower()
        gate.set()
        await asyncio.sleep(0)
        failed_sample = await svc.cached_checks()
        assert failed_sample and failed_sample[0].status == 'unknown'
        assert 'unavailable' in failed_sample[0].detail.lower()
        assert 'synthetic private' not in failed_sample[0].detail
    finally:
        gate.set()
        await svc.stop_cached_checks()


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['proof','endpoint','recent'])
async def test_five_slow_dialplan_reports_do_not_accumulate_workers(monkeypatch, stage):
    import threading
    import time
    from types import SimpleNamespace
    from services import connection_check as svc, pbx_setup, pbx_detect
    gate = threading.Event()
    started = []
    proof = {'endpoint':b'endpoint'.hex(),'routes':'routes','at':0,'body':'body'}
    def read(value, selected):
        def invoke():
            if selected == stage:
                started.append(True)
                gate.wait(2)
            return value
        return invoke
    monkeypatch.setattr(pbx_setup.journal, 'verified_dialplan', read(proof,'proof'))
    monkeypatch.setattr(pbx_detect, '_target_digest', read(b'endpoint','endpoint'))
    monkeypatch.setattr(pbx_detect, 'recent_dialplan_block', read(None,'recent'))
    monkeypatch.setattr(pbx_setup, '_runtime', lambda _: SimpleNamespace(agents=AsyncMock(return_value=[]),app=AsyncMock(return_value='fixture')))
    monkeypatch.setattr(pbx_setup, '_route_digest', lambda *a: 'routes')
    monkeypatch.setattr(svc, '_timeout', .02)
    for name in ('_host','_ari','_engine','_ports','_local_listener','_call_history','_hosted_knowledge'):
        monkeypatch.setattr(svc, name, AsyncMock(return_value={}))
    async def setup():
        return await pbx_setup.last_verified_dialplan()
    monkeypatch.setattr(svc, '_setup', setup)
    elapsed = []
    try:
        for _ in range(5):
            begin = time.monotonic()
            assert isinstance(await svc.report(), svc.Report)
            elapsed.append(time.monotonic()-begin)
        assert len(started) == 1
        assert max(elapsed) < .15
    finally:
        gate.set()
        await svc.stop_cached_checks()
