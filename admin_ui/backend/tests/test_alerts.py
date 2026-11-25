"""Synthetic observations exercise the durable Home alert source."""
import asyncio
from pathlib import Path
from unittest.mock import AsyncMock
from datetime import datetime, timezone

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
import pytest

from services.principal import Principal, get_principal
from services.route_policy import enforce

START = 1_700_000_000
PRIVATE = "synthetic private visitor notes 12025550123"


@pytest.fixture
def observe(tmp_path, monkeypatch):
    from services import alerts
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(tmp_path))
    clock = [START]
    monkeypatch.setattr(alerts, "_now", lambda: clock[0])
    facts = alerts.Facts()
    source = AsyncMock(return_value=facts)
    monkeypatch.setattr(alerts, "observe", source)
    async def tick(seconds=16):
        clock[0] += seconds
        return await alerts.evaluate()
    return alerts, facts, tick, source


@pytest.mark.asyncio
async def test_provider_requires_distinct_consecutive_fresh_checks_and_records_recurring_episodes(observe):
    alerts, facts, tick, _ = observe
    facts.providers, facts.provider_sample = {"local":False}, "a"
    assert not await tick()
    assert not await tick()  # Identical hub sample.
    facts.providers, facts.provider_sample = None, None
    assert not await tick()
    facts.providers, facts.provider_sample = {"local":False}, "b"
    first, = await tick()
    assert first["kind"] == "provider_down" and first["subject"] == "local"
    assert first["state"] == "open"
    facts.provider_sample = "d"
    same, = await tick()
    assert same["id"] == first["id"] and same["last_seen"] > first["last_seen"]
    ack = await alerts.acknowledge(first["id"], "actor-id")
    assert ack["acknowledged_by"] == "actor-id"
    assert (await alerts.acknowledge(first["id"], "other-id"))["acknowledged_by"] == "actor-id"
    facts.providers = None
    assert (await tick())[0]["state"] == "acknowledged"
    for n in range(2):
        facts.providers, facts.provider_sample = {"local":True}, "ok" + str(n)
        assert (await tick())[0]["state"] == "resolved"
        for sample in ("bad1","bad2"):
            facts.providers, facts.provider_sample = {"local":False}, sample+str(n)
            await tick()
    history = await alerts.list_alerts()
    assert len({item["id"] for item in history}) == 3
    assert len(await alerts.list_alerts(state="resolved")) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(("kind","key","bad","ok"), [
    ("agent_failing","agents",{"desk":{"failed":2,"unknown":1,"calls":5}},{"desk":{"failed":0,"unknown":0,"calls":5}}),
    ("export_stalled","export",{"enabled":True,"backlog":1,"oldest_enqueued_at":START-901,"quarantine_errors":{}},
     {"enabled":True,"backlog":0,"quarantine_errors":{}}),
    ("export_stalled","export",{"enabled":True,"backlog":0,"quarantine_errors":{"DataError":1}},
     {"enabled":False}),
    ("history_gap","gap",True,False),
    ("chat_report_held","held_chat_report",True,False),
    ("import_recovery","recovery",True,False),
])
async def test_each_rule_preserves_open_episode_while_source_unknown_and_resolves_on_recovery(observe,kind,key,bad,ok):
    alerts, facts, tick, _ = observe
    setattr(facts,key,bad)
    first, = await tick()
    assert first["kind"] == kind
    setattr(facts,key,None)
    assert (await tick())[0] == first
    setattr(facts,key,ok)
    assert (await tick())[0]["state"] == "resolved"


@pytest.mark.asyncio
async def test_restart_uses_real_container_start_and_initial_sample_is_a_baseline(observe):
    alerts, facts, tick, _ = observe
    facts.starts = {"ai_engine":START-3600}
    assert not await tick()
    facts.starts = {"ai_engine":START+20}
    first, = await tick()
    assert first["kind"] == "service_restarted"
    assert (await tick(120))[0] == first
    facts.starts = None
    assert (await tick())[0] == first
    facts.starts = {"ai_engine":START+160}
    episodes = await tick()
    assert len(episodes) == 2 and all(row["state"] == "open" for row in episodes)
    second = next(row for row in episodes if row["id"] != first["id"])
    assert (await alerts.acknowledge(first["id"], "actor-1"))["state"] == "acknowledged"
    assert (await alerts.acknowledge(first["id"], "actor-2"))["acknowledged_by"] == "actor-1"
    assert [row["id"] for row in await alerts.list_alerts(state="open")] == [second["id"]]
    facts.starts = {}
    await tick(24*3600)
    assert not await alerts.list_alerts(state="open")
    expired, = await alerts.list_alerts(state="resolved")
    assert expired["id"] == second["id"]
    assert (await alerts.acknowledge(second["id"], "late"))["acknowledged_by"] is None


@pytest.mark.asyncio
async def test_evaluators_claim_one_slot_and_failed_or_abandoned_workers_can_be_replaced(observe):
    alerts, facts, tick, source = observe
    facts.gap=True
    gate=asyncio.Event()
    started=asyncio.Event()
    async def wait():
        started.set()
        await gate.wait()
        return facts
    source.side_effect=wait
    active=asyncio.create_task(tick())
    await started.wait()
    assert await tick(1) == []
    assert source.await_count == 1
    gate.set()
    first,=await active
    assert (await tick(1))[0] == first and source.await_count == 1
    await tick(15)
    assert source.await_count == 2


@pytest.mark.asyncio
async def test_hub_facts_drop_arbitrary_or_stale_labels_and_do_not_store_prose(observe):
    alerts, facts, tick, _=observe
    raw={"ai_engine":{"freshness":"fresh","state":"degraded","updated_at":"stamp",
         "details":{"providers":{"local":{"ready":False,"message":PRIVATE},PRIVATE:{"ready":False},
                                 "empty":{},"unknown":{"ready":"failure"}}}}}
    scope = alerts.ProviderScope({"local"}, {"local"}, {}, True)
    assert alerts.provider_facts({"components":raw}, scope) == ("stamp",{"local":False})
    facts.providers, facts.provider_sample = {"local":False,PRIVATE:False},"a"
    await tick()
    facts.provider_sample="b"
    rows=await tick()
    assert [row["subject"] for row in rows] == ["local"]
    assert PRIVATE not in str(rows)
    raw["ai_engine"]["freshness"]="stale"
    assert alerts.provider_facts({"components":raw}, scope) == (None,None)


def test_real_routes_check_grants_and_acknowledgement_actor(observe):
    from api import alerts as routes
    alerts, facts, _, _=observe
    facts.gap=True
    app=FastAPI(dependencies=[Depends(enforce)])
    app.include_router(routes.router,prefix="/api")
    grants=frozenset({"config.read","calls.read"})
    user = Principal("user","viewer-id","viewer",grants,False)
    app.dependency_overrides[get_principal]=lambda:user
    client=TestClient(app)
    asyncio.run(alerts.evaluate())
    first=client.get("/api/alerts").json()["alerts"][0]
    endpoint=f"/api/alerts/{first['id']}/acknowledge"
    assert client.post(endpoint).status_code==403
    user=Principal("user","recovery","operator",grants,True)
    assert client.post(endpoint).json()["acknowledged_by"]=="recovery"
    user=Principal("user","viewer-id","viewer",grants,False)
    assert client.get("/api/alerts",params={"state":"acknowledged"}).json()["alerts"][0].get("acknowledged_by") is None
    assert client.get("/api/alerts",params={"limit":101}).status_code==422


@pytest.mark.asyncio
async def test_new_service_after_valid_baseline_and_private_sample_is_never_saved(observe):
    alerts, facts, tick, _ = observe
    facts.starts = {}
    facts.providers, facts.provider_sample = {"local": False}, PRIVATE
    assert not await tick()
    facts.starts = None
    await tick()
    facts.starts = {"ai_engine": START+23}
    rows = await tick()
    assert [row["kind"] for row in rows] == ["service_restarted"]
    assert PRIVATE.encode() not in alerts._path().read_bytes()
    assert not (alerts._path().stat().st_mode & 0o077)


def test_stale_worker_cannot_overwrite_new_evaluation(observe):
    alerts, facts, _, _ = observe
    previous = alerts._claim(START)
    assert previous and alerts._claim(START+44) is None
    newer = alerts._claim(START+46)
    assert previous != newer
    facts.gap=True
    alerts._apply(newer,facts,START+47)
    facts.gap=False
    alerts._apply(previous,facts,START+48)
    assert alerts._read("open",1,False,True,True)[0]["kind"]=="history_gap"


def test_last_five_stage_outcomes_use_only_active_roster_and_real_call_order(tmp_path, monkeypatch):
    import json
    import sqlite3
    from contextlib import closing
    from services.home_health import agent_health
    agents, calls = tmp_path/"agents.db", tmp_path/"calls.db"
    monkeypatch.setenv("AGENTS_DB_PATH", str(agents))
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(calls))
    with closing(sqlite3.connect(agents)) as db, db:
        db.execute("CREATE TABLE agents(slug TEXT,is_active INTEGER)")
        db.executemany("INSERT INTO agents VALUES(?,?)", [("front",1),("idle",1),("retired",0)])
    with closing(sqlite3.connect(calls)) as db, db:
        db.execute("CREATE TABLE call_records(id INTEGER PRIMARY KEY,context_name TEXT,start_time TEXT,outcome TEXT,diagnostics_snapshot TEXT)")
        sample = {"stage_events":{"v":1,"events":{}, "errors":{"greeting":{"at_ms":10,"source":"provider","error_class":"authentication"}}}}
        db.executemany("INSERT INTO call_records VALUES(?, 'front', ?, ?, ?)", [
            (1,"2026-01-01T16:00:00+10:00","abandoned",None),
            (2,"2026-01-01T07:00:00Z","completed",json.dumps(sample)),
            (3,"2026-01-01T08:00:00Z","transferred",None),
            (4,"2026-01-01T09:00:00Z","error",None),
            (5,"2026-01-01T10:00:00Z","completed",None),
            (6,"2026-01-01T10:00:00Z","unrecorded",None),
        ])
    groups = agent_health()
    assert groups["front"] == {"calls":5,"failed":2,"unknown":1,"outcomes":["unknown","ok","failed","ok","failed"]}
    assert groups["idle"]["outcomes"] == [] and "retired" not in groups


@pytest.mark.asyncio
async def test_home_lifespan_tears_down_shared_probe_and_alert_timers(monkeypatch):
    from api import live_status
    from services import alerts
    async def forever():
        await asyncio.Event().wait()
    monkeypatch.setattr(alerts, "periodic", forever)
    from services import chat_alert_evaluator, pbx_registration_monitor
    monkeypatch.setattr(pbx_registration_monitor, "periodic", forever)
    monkeypatch.setattr(chat_alert_evaluator,"initialize",lambda:None)
    monkeypatch.setattr(chat_alert_evaluator,"periodic",forever)
    probe=asyncio.create_task(forever())
    monkeypatch.setattr(live_status,"_probe_task",probe)
    try:
        before=asyncio.all_tasks()
        async with alerts.background():
            background = asyncio.all_tasks()-before
            assert {job.get_name() for job in background} == {
                "home-alert-evaluator", "pbx-alert-evaluator", "pbx-registration-monitor",
            }
        assert all(job.done() for job in background)
        assert probe.cancelled() and live_status._probe_task is None
    finally:
        probe.cancel()
        await asyncio.gather(probe, return_exceptions=True)


def test_home_roster_page_has_a_bounded_cursor_and_requires_both_grants(observe,monkeypatch,tmp_path):
    from api import alerts as routes
    import sqlite3
    from contextlib import closing
    monkeypatch.setenv("AGENTS_DB_PATH",str(tmp_path/"agents.db"))
    monkeypatch.setenv("CALL_HISTORY_DB_PATH",str(tmp_path/"empty.db"))
    with closing(sqlite3.connect(tmp_path/"agents.db")) as db, db:
        db.execute("CREATE TABLE agents(slug TEXT,is_active INTEGER)")
        db.executemany("INSERT INTO agents VALUES(?,1)",[(s,) for s in ["alpha","beta","gamma"]])
    actor=[Principal("user","reader","viewer",frozenset({"calls.read","config.read"}),False)]
    app=FastAPI(dependencies=[Depends(enforce)])
    app.include_router(routes.router,prefix="/api")
    app.dependency_overrides[get_principal]=lambda:actor[0]
    client=TestClient(app)
    first=client.get("/api/home/agents",params={"limit":2}).json()
    assert [r["slug"] for r in first["agents"]]==["alpha","beta"] and first["next_after"]=="beta"
    assert client.get("/api/home/agents",params={"after":"beta"}).json()["agents"][0]["slug"]=="gamma"
    actor[0]=Principal("user","reader","viewer",frozenset({"config.read"}),False)
    assert client.get("/api/home/agents").status_code==403


def test_trends_use_six_four_hour_buckets_and_exclude_out_of_window_rows(tmp_path,monkeypatch):
    from services import home_health
    import sqlite3
    from contextlib import closing
    path=tmp_path/"calls.db"
    monkeypatch.setenv("CALL_HISTORY_DB_PATH",str(path))
    end=datetime(2026,1,2,tzinfo=timezone.utc)
    with closing(sqlite3.connect(path)) as db,db:
        db.execute("CREATE TABLE call_records(start_time TEXT,outcome TEXT)")
        db.executemany("INSERT INTO call_records VALUES(?,?)",[
            ("2026-01-01T01:00:00+02:00","completed"),("2026-01-01T00:00:00Z","completed"),
            ("2026-01-01T04:00:00Z","error"),("2026-01-01T04:01:00Z","transferred"),
            ("2026-01-02T00:00:00Z","completed")])
        db.execute("ALTER TABLE call_records ADD COLUMN routing_method TEXT")
        db.execute("INSERT INTO call_records VALUES('2026-01-01T04:05:00Z','failed','system_phone')")
    counts=home_health.trends(end)
    assert [(p["calls"],p["successful"]) for p in counts] == [(1,1),(2,1),(0,0),(0,0),(0,0),(0,0)]


def test_overlapping_independent_processes_share_one_evaluation_lease(observe):
    import subprocess
    import sys
    program = "from services.alerts import _claim; print(int(_claim(1700000000) is not None))"
    workers = [subprocess.Popen([sys.executable,"-c",program],stdout=subprocess.PIPE) for _ in range(2)]
    assert sorted(worker.communicate(timeout=8)[0].strip() for worker in workers) == [b"0",b"1"]


def test_missing_roster_or_call_store_is_an_unknown_alert_source_until_it_returns(tmp_path, monkeypatch):
    from services import home_health
    import sqlite3
    from contextlib import closing
    roster, history = tmp_path/"agents.db", tmp_path/"calls.db"
    monkeypatch.setenv("AGENTS_DB_PATH",str(roster))
    monkeypatch.setenv("CALL_HISTORY_DB_PATH",str(history))
    with pytest.raises(FileNotFoundError):
        home_health.agent_health(require_observed_sources=True)
    with closing(sqlite3.connect(roster)) as db,db:
        db.execute("CREATE TABLE agents(slug TEXT,is_active INTEGER)")
        db.execute("INSERT INTO agents VALUES('desk',1)")
    with pytest.raises(FileNotFoundError):
        home_health.agent_health(require_observed_sources=True)
    with closing(sqlite3.connect(history)) as db,db:
        db.execute("CREATE TABLE call_records(id INTEGER PRIMARY KEY,context_name TEXT,start_time TEXT,outcome TEXT)")
    assert home_health.agent_health(require_observed_sources=True)["desk"]["calls"]==0
    with closing(sqlite3.connect(roster)) as db,db:
        db.execute("DELETE FROM agents")
    assert home_health.agent_health(require_observed_sources=True)=={}


def test_admin_tests_isolate_home_state_and_explicit_installations_select_the_private_volume(tmp_path,monkeypatch):
    import auth
    from services import alerts
    monkeypatch.delenv("AAVA_ADMIN_STATE_DIR",raising=False)
    assert alerts._path()==tmp_path/"alerts.db"
    monkeypatch.setattr(auth, "USERS_PATH", str(tmp_path/"direct"/"users.json"))
    assert alerts._path()==tmp_path/"direct"/"alerts.db"
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR",str(tmp_path/"mounted"))
    assert alerts._path()==tmp_path/"mounted"/"alerts.db"


@pytest.mark.asyncio
async def test_persisted_alert_get_is_independent_of_blocked_observation(observe, monkeypatch):
    from api import alerts as routes
    alerts, facts, tick, source = observe
    facts.gap = True
    original, = await tick()
    import httpx
    entered, release = asyncio.Event(), asyncio.Event()
    async def wait():
        entered.set()
        await release.wait()
        return facts
    source.side_effect = wait
    worker = asyncio.create_task(tick())
    await entered.wait()
    app = FastAPI(dependencies=[Depends(enforce)])
    app.include_router(routes.router, prefix="/api")
    principal = Principal("user", "operator", "viewer", frozenset({"calls.read", "config.read"}), False)
    app.dependency_overrides[get_principal] = lambda: principal
    try:
        # Even if the slow worker's lease expires during a long pause, GET
        # cannot acquire a second evaluation or wait for either observation.
        monkeypatch.setattr(alerts, "_now", lambda: START + 160)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://fixture") as client:
            response = await asyncio.wait_for(client.get("/api/alerts", params={"state":"open","limit":1}), timeout=2)
        assert response.status_code == 200
        visible = response.json()
        assert visible["attention"]["id"] == visible["alerts"][0]["id"] == original["id"]
        assert source.await_count == 2
    finally:
        release.set()
        await worker


@pytest.mark.asyncio
async def test_used_provider_instances_and_pipeline_readiness_ignore_unused_and_reconcile_removal(tmp_path, monkeypatch):
    import sqlite3
    from contextlib import closing
    import settings
    import yaml
    from services import alerts
    from api import live_status, call_export
    from services import home_health, config_writers

    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(tmp_path))
    db = tmp_path/"agents.db"
    monkeypatch.setenv("AGENTS_DB_PATH", str(db))
    base = tmp_path/"base.yaml"
    monkeypatch.setattr(settings, "CONFIG_PATH", str(base))
    monkeypatch.setattr(settings, "LOCAL_CONFIG_PATH", str(tmp_path/"override.yaml"))
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("CREATE TABLE agents(provider TEXT, extra_json TEXT, is_active INTEGER)")
        conn.executemany("INSERT INTO agents VALUES (?,?,?)", [
            ("blue", "{}", 1), ("blue", "{}", 1), ("idle", "{}", 0),
            ("overridden", '{"pipeline":"agent_pipe"}', 1)])
    cfg = {"default_provider": "default_pipe", "providers": {name: {"type": "deepgram"} for name in
           ("blue","idle","overridden","unused","agent_pipe","shared_llm","spare_llm")},
           "pipelines": {name: {"stt":"local_stt","llm":llm,"tts":"local_tts"} for name,llm in
           [("default_pipe","shared_llm"),("agent_pipe","shared_llm"),("unused_pipe","spare_llm")]}}
    base.write_text(yaml.safe_dump(cfg))
    def pipe(llm, healthy):
        return {"llm":llm, "stt":"local_stt", "tts":"local_tts", "valid":True, "healthy":healthy,
                "failures":[] if healthy else [{"component":"llm","key":llm,"error":PRIVATE}]}
    engine = {"freshness":"fresh","state":"degraded","updated_at":"a", "details":{
        "providers": {name: {"ready":False, "reason":"missing_config"} for name in ("blue","idle","overridden","unused","agent_pipe")},
        "pipelines": {"default_pipe":pipe("shared_llm", False), "agent_pipe":pipe("shared_llm", True),
                      "unused_pipe":pipe("spare_llm", False)}}}
    monkeypatch.setattr(live_status,"get_live_status",AsyncMock(return_value={"components":{"ai_engine":engine}}))
    monkeypatch.setattr(call_export,"get_export_status",AsyncMock(return_value=None))
    monkeypatch.setattr(alerts,"_starts",lambda:{})
    monkeypatch.setattr(alerts,"_pending_recovery",lambda:False)
    monkeypatch.setattr(config_writers,"history_incomplete",lambda:False)
    monkeypatch.setattr(home_health,"agent_health",lambda **kwargs:{})
    now = [START]
    monkeypatch.setattr(alerts, "_now", lambda: now[0])
    async def advance():
        now[0] += 16
        return await alerts.evaluate()
    assert await advance() == []
    engine["freshness"] = "stale"
    assert await advance() == []
    engine.update(freshness="fresh", updated_at="b")
    rows = await advance()
    assert {r["subject"] for r in rows if r["state"]=="open"} == {"blue","shared_llm"}
    engine["details"]["providers"].pop("blue")
    engine["updated_at"] = "c"
    assert all(row["state"] == "open" for row in await advance())
    saved = base.read_text()
    base.write_text("{")
    assert all(row["state"] == "open" for row in await advance())
    base.write_text(saved)
    del cfg["providers"]["blue"]
    base.write_text(yaml.safe_dump(cfg))
    rows = {r["subject"]:r for r in await advance()}
    assert rows["blue"]["state"] == "resolved" and rows["blue"]["resolution_reason"] == "provider_removed"
    assert rows["shared_llm"]["state"] == "open"
    assert PRIVATE not in str(rows)


@pytest.mark.asyncio
async def test_expired_event_in_an_existing_database_is_history_before_worker_poll(observe, monkeypatch):
    alerts, facts, tick, _ = observe
    facts.starts = {}
    await tick()
    facts.starts = {"ai_engine":START+20}
    event, = await tick()
    monkeypatch.setattr(alerts, "_now", lambda: START + 20 + 86400)
    assert not await alerts.list_alerts(state="open")
    expired, = await alerts.list_alerts(state="resolved")
    assert expired["id"] == event["id"] and expired["resolution_reason"] == "expired"
    assert (await alerts.acknowledge(event["id"], "late"))["state"] == "resolved"


@pytest.mark.asyncio
async def test_existing_alert_schema_and_acknowledged_condition_survive_worker_upgrade(observe):
    from contextlib import closing
    import sqlite3
    alerts, facts, tick, _ = observe
    with closing(sqlite3.connect(alerts._path())) as db, db:
        db.execute("""CREATE TABLE alerts(id TEXT PRIMARY KEY,kind TEXT,subject TEXT,severity TEXT,summary TEXT,
                      detail TEXT,first_seen REAL,last_seen REAL,state TEXT,acknowledged_by TEXT,acknowledged_at REAL)""")
        db.execute("CREATE UNIQUE INDEX live_alert ON alerts(kind,subject) WHERE state != 'resolved'")
        db.execute("CREATE TABLE observations(kind TEXT,subject TEXT,sample TEXT,count INTEGER,PRIMARY KEY(kind,subject))")
        db.execute("INSERT INTO observations VALUES ('service_sample','clock',?,0)", (str(START-10),))
        db.execute("""INSERT INTO alerts VALUES ('previous','history_gap','history','warning','fixture','fixture',
                      ?,?,'acknowledged','fixture-actor',?)""", (START-10,START-10,START-8))
    facts.gap = True
    facts.starts = {"admin_ui": START+5}
    await tick()
    facts.starts = {"admin_ui": START+19}
    await tick()
    assert len(await alerts.list_alerts(state="open")) == 2
    old, = await alerts.list_alerts(state="acknowledged",include_actor=True)
    assert old["id"] == "previous" and old["acknowledged_by"] == "fixture-actor"

def test_held_whatsapp_alert_is_generic_and_read_only(tmp_path, monkeypatch):
    from services import alerts
    import sqlite3
    path = tmp_path / "accounts.db"
    monkeypatch.setattr(alerts, "account_db_path", lambda: path)
    assert alerts._held_chat_report() is None and not path.exists()
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE chat_subscriptions(channel, state, reason, paused, owner)")
        db.executemany("INSERT INTO chat_subscriptions VALUES(?,?,?,?,?)", [
            ("whatsapp","held","quiet_hours",0,PRIVATE),
            ("slack","held","template_unavailable",0,PRIVATE),
            ("whatsapp","held","awaiting_customer",1,PRIVATE)])
        db.commit()
        assert alerts._held_chat_report() is False
        db.execute("UPDATE chat_subscriptions SET paused=0 WHERE reason='awaiting_customer'")
        db.commit()
        assert alerts._held_chat_report() is True
        db.execute("UPDATE chat_subscriptions SET state='sent'")
        db.commit()
        assert alerts._held_chat_report() is False
