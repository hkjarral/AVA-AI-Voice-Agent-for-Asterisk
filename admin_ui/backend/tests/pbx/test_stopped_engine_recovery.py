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
@pytest.mark.parametrize("verified_topology", [True, False])
async def test_failed_recreate_recovers_prior_environment_with_stopped_engine(
    setup_runtime,
    monkeypatch,
    tmp_path,
    verified_topology,
):
    # The production recreation adapter now requires actual stack provenance.
    # Keep this transaction double explicit about that authority and its saved
    # environment, instead of returning only an unrelated Docker State object.
    r = setup_runtime
    project = tmp_path / "project"
    project.mkdir()
    (project / "docker-compose.yml").write_text(
        "services:\n  ai_engine:\n    image: invented/engine:offline\n"
    )
    env_path = project / ".env"
    env_path.write_bytes(r.env)
    env_path.chmod(0o600)
    monkeypatch.setenv("PROJECT_ROOT", str(project))
    monkeypatch.delenv("HOSTNAME", raising=False)
    monkeypatch.delenv("AAVA_ADMIN_UI_CONTAINER_NAME", raising=False)

    def labels(service):
        if not verified_topology:
            return {}
        return {
            "com.docker.compose.project": "fixture",
            "com.docker.compose.service": service,
            "com.docker.compose.project.working_dir": str(project),
            "com.docker.compose.project.config_files": str(
                project / "docker-compose.yml"
            ),
            "com.docker.compose.project.environment_file": str(env_path),
        }

    state = {
        "Running": True,
        "Status": "running",
        "Restarting": False,
        "Paused": False,
        "Pid": 37,
    }
    engine = SimpleNamespace(id="fixture-engine", name="ai_engine", reload=lambda: None)
    engine.attrs = {
        "State": state,
        "Config": {"Labels": labels("ai_engine"), "Env": r.env.decode().splitlines()},
        "Mounts": [],
    }
    admin = SimpleNamespace(id="fixture-admin", name="admin_ui", reload=lambda: None)
    admin.attrs = {
        "State": {"Running": True},
        "Config": {"Labels": labels("admin_ui")},
        "Mounts": [
            {
                "Type": "bind",
                "Source": str(project),
                "Destination": str(project),
                "RW": True,
            },
        ],
    }
    rows = {"ai_engine": engine, "admin_ui": admin}
    client = Mock()

    def get(name):
        if name not in rows:
            raise docker.errors.NotFound("synthetic absent")
        return rows[name]

    def matches(row, terms):
        return all(
            row.attrs["Config"]["Labels"].get(term.split("=", 1)[0])
            == term.split("=", 1)[1]
            for term in terms
        )

    def listed(*, all, filters):
        terms = filters["label"]
        terms = [terms] if isinstance(terms, str) else terms
        return [row for row in rows.values() if matches(row, terms)]

    client.containers.get.side_effect = get
    client.containers.list.side_effect = listed
    monkeypatch.setattr(docker, "from_env", lambda **kwargs: client)

    async def stats():
        if not state["Running"]:
            raise ConnectionError
        return {"active_calls": 0}

    async def actual_env_path():
        return str(env_path)

    previous_persist = r.persist_env

    async def persist(before, after, actor):
        assert env_path.read_bytes() == before
        await previous_persist(before, after, actor)
        env_path.write_bytes(after)

    r.env_path, r.persist_env = actual_env_path, persist
    monkeypatch.setattr(system, "_fetch_ai_engine_sessions_stats", stats)
    attempts = []

    def recreate(root, **options):
        assert root == str(project) and env_path.read_bytes() == r.env
        assert "-p fixture" in options["command"]
        assert "--env-file .env" in options["command"]
        attempts.append(r.env)
        first = len(attempts) == 1
        state.update(
            Running=not first,
            Status="exited" if first else "running",
            Pid=0 if first else 41,
        )
        engine.attrs["Config"]["Env"] = r.env.decode().splitlines()
        return (1 if first else 0, "")

    monkeypatch.setattr(system, "_run_updater_ephemeral", recreate)
    monkeypatch.setattr(
        system, "_project_host_root_from_admin_ui_container", lambda: str(project)
    )
    production = Runtime()
    r.recreate = production.recreate
    r.engine_idle = production.engine_idle
    candidate = await setup.preview(ADMIN, runtime=r)
    report = await setup.apply(candidate.plan_id, ADMIN, consent=True, runtime=r)
    if verified_topology:
        assert report.outcome == "rolled_back"
        assert len(attempts) == 2 and attempts[1] == r.original_env
        assert state["Running"]
        assert engine.attrs["Config"]["Env"] == r.original_env.decode().splitlines()
    else:
        assert report.outcome == "rollback_failed"
        assert attempts == []
    assert env_path.read_bytes() == r.original_env
    assert r.env == r.original_env and r.raw == r.loaded == r.original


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
