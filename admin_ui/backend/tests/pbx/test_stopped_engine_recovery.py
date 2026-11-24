from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
import docker
import pytest
from api import system
from services import pbx_setup as setup
from services.pbx_setup_runtime import Runtime
from services.principal import Principal

ADMIN = Principal("user","operator-id","fixture-admin", frozenset({"config.read"}),True)


@pytest.mark.asyncio
async def test_failed_recreate_recovers_prior_environment_with_stopped_engine(setup_runtime, monkeypatch):
    r = setup_runtime
    state = {"Running":True,"Status":"running","Restarting":False,"Paused":False,"Pid":37}
    client = Mock()
    client.containers.get.return_value.attrs = {"State":state}
    monkeypatch.setattr(docker, "from_env", lambda **kw:client)
    async def stats():
        if not state["Running"]:
            raise ConnectionError
        return {"active_calls":0}
    monkeypatch.setattr(system, "_fetch_ai_engine_sessions_stats", stats)
    attempts = []
    def recreate(root, **options):
        attempts.append(r.env)
        first = len(attempts) == 1
        state.update(Running=not first,Status="exited" if first else "running",Pid=0 if first else 41)
        return (1 if first else 0, "")
    monkeypatch.setattr(system, "_run_updater_ephemeral", recreate)
    monkeypatch.setattr(system, "_project_host_root_from_admin_ui_container", lambda:"/fixture")
    production = Runtime()
    r.recreate = production.recreate
    r.engine_idle = production.engine_idle
    candidate = await setup.preview(ADMIN,runtime=r)
    report = await setup.apply(candidate.plan_id, ADMIN, consent=True, runtime=r)
    assert report.outcome == "rolled_back"
    assert len(attempts) == 2 and attempts[1] == r.original_env
    assert state["Running"] and r.env == r.original_env and r.raw == r.loaded == r.original


@pytest.mark.asyncio
@pytest.mark.parametrize("state", [
    {"Running":False,"Status":"restarting","Restarting":True,"Paused":False,"Pid":0},
    {"Running":False,"Status":"exited","Restarting":False,"Paused":False,"Pid":71},
    {"Running":True,"Status":"running","Restarting":False,"Paused":False,"Pid":71},
    {"Running":False}, {},
])
async def test_unverified_or_live_process_cannot_stand_in_for_zero_calls(monkeypatch,state):
    monkeypatch.setattr(system, "_fetch_ai_engine_sessions_stats", AsyncMock(return_value=None))
    client = Mock()
    client.containers.get.return_value.attrs = {"State":state}
    monkeypatch.setattr(docker,"from_env",lambda **kw:client)
    assert not await Runtime().engine_idle()


@pytest.mark.asyncio
async def test_new_pbx_call_defers_rollback_and_tells_operator_when_to_retry(setup_runtime, monkeypatch):
    r = setup_runtime
    original = r.helper
    busy = False
    async def helper(d, req, *, write=False):
        result = await original(d, req, write=write)
        if busy and req["op"] == "detect":
            result["channels"] = 1
        return result
    async def fail_probe(*_):
        nonlocal busy
        busy = True
        return False
    r.helper, r.probe = helper, fail_probe
    candidate = await setup.preview(ADMIN,runtime=r)
    report = await setup.apply(candidate.plan_id, ADMIN, consent=True,runtime=r)
    assert report.outcome == "rollback_failed"
    assert "calls in progress" in report.message.lower() and "idle" in report.message.lower()
    busy = False
    assert (await setup.resolve(report.run_id,ADMIN,runtime=r)).outcome == "rolled_back"
