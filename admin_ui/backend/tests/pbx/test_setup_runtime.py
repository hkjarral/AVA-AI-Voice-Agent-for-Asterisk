from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
import pytest
import settings
from api import system
from services import pbx_engine_probe, pbx_launcher
from services.pbx_setup_runtime import Runtime, HelperFailed
from services.revisions import Actor

pytestmark = pytest.mark.asyncio
ACTOR = Actor("operator", "user", "fixture-account")


@pytest.mark.parametrize(("stats", "expected"), [
    (None, False), ({}, False), ({"active_calls": False}, False),
    ({"active_sessions": "0"}, False), ({"active_calls": -1}, False),
    ({"active_calls": 0, "active_sessions": 1}, False),
    ({"active_calls": 0}, True), ({"active_sessions": 0}, True),
])
async def test_idle_requires_explicit_zero(monkeypatch, stats, expected):
    monkeypatch.setattr("services.pbx_setup_runtime._engine_stopped", lambda: False)
    monkeypatch.setattr(system, "_fetch_ai_engine_sessions_stats", AsyncMock(return_value=stats))
    assert await Runtime().engine_idle() is expected


async def test_helper_binds_derived_identity_and_preserves_post_publish_proof(monkeypatch):
    d = SimpleNamespace(config_dir="/fixture/config", socket="/fixture/ctl", socket_uid=42, socket_gid=43)
    launch = AsyncMock(return_value={"ok": True, "result": {"channels": 0}})
    monkeypatch.setattr(pbx_launcher, "run_helper", launch)
    assert await Runtime().helper(d, {"op": "detect"}) == {"channels": 0}
    launch.assert_awaited_once_with({"op":"detect"}, paths=pbx_launcher.HostPaths(d.config_dir, d.socket),
                                    ids=pbx_launcher.HostIds(42, 43), read_only=True)
    launch.return_value = {"ok":False, "error":"private fixture output", "written_sha256":"d"*64}
    with pytest.raises(HelperFailed) as failure:
        await Runtime().helper(d, {"op":"write_dialplan"}, write=True)
    assert failure.value.written_sha256 == "d"*64
    assert "private fixture" not in str(failure.value)
    assert launch.await_args.kwargs["read_only"] is False


async def test_candidate_uses_only_configured_origin(monkeypatch):
    monkeypatch.setattr(system, "_ari_env_settings", lambda: {
        "scheme":"https","host":"fixture","port":1234,"username":"previous","password":"previous"})
    probe = AsyncMock(return_value={"reachable":True,"login":True})
    monkeypatch.setattr(pbx_engine_probe, "probe_candidate_ari", probe)
    assert await Runtime().probe("candidate", "replacement")
    probe.assert_awaited_once_with(scheme="https", host="fixture", port=1234,
                                   username="candidate", password="replacement")
    probe.return_value = {"reachable":False,"login":True}
    assert not await Runtime().probe("candidate", "replacement")


@pytest.fixture
def env(tmp_path, monkeypatch):
    path = tmp_path/".env"
    monkeypatch.setattr(settings, "ENV_PATH", str(path))
    monkeypatch.setattr(settings, "LOCAL_CONFIG_PATH", str(tmp_path/"local.yaml"))
    monkeypatch.setattr(settings, "CONFIG_PATH", str(tmp_path/"base.yaml"))
    (tmp_path/"base.yaml").write_text("{}\n")
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(tmp_path))
    return path


async def test_env_checks_presence_and_bytes_and_restores_without_backup(env):
    rt = Runtime()
    assert await rt.env_path() == str(env)
    assert await rt.read_env() is None
    await rt.persist_env(None, b"", ACTOR)
    assert env.is_file()
    with pytest.raises(ValueError):
        await rt.persist_env(None, b"OTHER=stale\n", ACTOR)
    value = b"ASTERISK_ARI_PASSWORD=synthetic-value\n"
    await rt.persist_env(b"", value, ACTOR)
    assert await rt.read_env() == value
    env.write_bytes(value+b"OTHER=keep\n")
    with pytest.raises(ValueError):
        await rt.persist_env(value, None, ACTOR)
    await rt.persist_env(await rt.read_env(), None, ACTOR)
    assert not env.exists()
    assert not list(env.parent.glob(".env.bak*"))
    from services.revisions import RevisionStore
    history = RevisionStore()
    revisions = [r for r in history.list(target="env") if r.has_secret_change]
    assert len(revisions) == 2
    for revision in revisions:
        for changes in (revision.changes, revision.inverse):
            assert any({"secret": True} in (change["before"], change["after"]) for change in changes)
    assert all(b"synthetic-value" not in path.read_bytes() for path in env.parent.rglob("*")
               if path.is_file())


async def test_env_refuses_link_and_large_file(env):
    env.symlink_to(env.parent/"base.yaml")
    with pytest.raises(ValueError):
        await Runtime().read_env()
    env.unlink()
    env.write_bytes(bytes(2*1024*1024+1))
    with pytest.raises(ValueError):
        await Runtime().read_env()


async def test_verify_running_engine_bindings_and_legacy_aliases(env, monkeypatch):
    import docker
    client = Mock()
    monkeypatch.setattr(docker,"from_env",lambda **kwargs: client)
    env.write_text("ARI_USERNAME=fixture\nARI_PASSWORD=a=b\n")
    attrs = {"State":{"Running":True},"Config":{"Env":["ASTERISK_ARI_USERNAME=fixture","ARI_PASSWORD=a=b"]}}
    client.containers.get.return_value.attrs = attrs
    rt = Runtime()
    assert await rt.engine_matches_env()
    client.containers.get.assert_called_with("ai_engine")
    attrs["Config"]["Env"].append("ASTERISK_ARI_PASSWORD=stale")
    assert not await rt.engine_matches_env()
    env.write_text("")
    assert not await rt.engine_matches_env()
    attrs["Config"]["Env"] = []
    assert await rt.engine_matches_env()
    attrs["State"]["Running"] = False
    assert not await rt.engine_matches_env()
    assert client.close.called


async def test_recreate_only_idle_engine_and_hide_updater_output(monkeypatch):
    stats = AsyncMock(return_value={"active_calls":1})
    monkeypatch.setattr(system,"_fetch_ai_engine_sessions_stats",stats)
    binding = {"host_root":"/fixture/project"}
    monkeypatch.setattr(system,"_compose_operation_binding",lambda _:binding)
    compose = Mock(return_value="fixture command")
    run = Mock(return_value=(0, "private output"))
    monkeypatch.setattr(system,"_compose_service_command", compose)
    monkeypatch.setattr(system,"_run_updater_ephemeral", run)
    assert not await Runtime().recreate()
    run.assert_not_called()
    stats.return_value = {"active_calls":0}
    assert await Runtime().recreate()
    compose.assert_called_once_with("ai_engine", build=False, recreate=True, binding=binding)
    run.assert_called_once_with("/fixture/project",env={"PROJECT_ROOT":"/fixture/project"},
                                command="fixture command",timeout_sec=60)
    run.return_value = (1, "private failure")
    assert not await Runtime().recreate()


async def test_agent_roster_projects_only_routing_fields(tmp_path, monkeypatch):
    import sqlite3
    from api import config
    path = tmp_path/"agents.db"
    monkeypatch.setenv("AGENTS_DB_PATH", str(path))
    rt = Runtime()
    assert await rt.agents() == []
    assert not path.exists()
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE agents(slug TEXT, is_active INTEGER, private_text TEXT)")
        db.execute("INSERT INTO agents VALUES ('desk',1,'private fixture')")
    assert await rt.agents() == [{"slug":"desk", "is_active":1}]
    monkeypatch.setattr(config, "_read_merged_config_dict", lambda: {"asterisk":{"app_name":"fixture-app"}})
    assert await rt.app() == "fixture-app"


@pytest.mark.parametrize(("code","proof","refused_before_write"), [
    ("stale",None,True), ("calls_in_progress",None,True), ("existing_resource",None,True),
    ("helper_timeout",None,False), ("stale","b"*64,False), ("stale","invalid",False),
])
async def test_only_proven_prepublication_rejections_release_intent(monkeypatch, code, proof, refused_before_write):
    reply = {"ok":False, "error":code}
    if proof is not None:
        reply["written_sha256"] = proof
    monkeypatch.setattr(pbx_launcher, "run_helper", AsyncMock(return_value=reply))
    detection = SimpleNamespace(config_dir="/fixture/config",socket="/fixture/ctl",socket_uid=42,socket_gid=43)
    with pytest.raises(HelperFailed) as failure:
        await Runtime().helper(detection, {"op":"write_ari_user"}, write=True)
    assert failure.value.before_write is refused_before_write


async def test_recreate_uses_one_verified_compose_binding_and_its_host_root(monkeypatch):
    monkeypatch.setattr(system, '_fetch_ai_engine_sessions_stats', AsyncMock(return_value={'active_calls':0}))
    binding={'host_root':'/fixture/operator project','project':'fixture-project'}
    resolve=Mock(return_value=binding)
    monkeypatch.setattr(system,'_compose_operation_binding',resolve,raising=False)
    command=Mock(return_value='verified bound recreate')
    monkeypatch.setattr(system,'_compose_service_command',command)
    run=Mock(return_value=(0,''))
    monkeypatch.setattr(system,'_run_updater_ephemeral',run)
    monkeypatch.setattr(system,'_project_host_root_from_admin_ui_container',lambda:'/wrong/unbound/root')
    assert await Runtime().recreate()
    resolve.assert_called_once_with('ai_engine')
    command.assert_called_once_with('ai_engine',build=False,recreate=True,binding=binding)
    run.assert_called_once_with(binding['host_root'],env={'PROJECT_ROOT':binding['host_root']},command='verified bound recreate',timeout_sec=60)
