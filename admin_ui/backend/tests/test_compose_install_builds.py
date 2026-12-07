"""Exercise the selected build/start sequence without a real Docker daemon."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from api import system, wizard, rebuild_jobs  # noqa: E402

ROOT = Path(__file__).resolve().parents[3]


def bound_fixture(monkeypatch, root, *, files='-f docker-compose.yml -f docker-compose.gpu.yml'):
    binding = {'host_root': root, 'project_root': root, 'project': 'asterisk-ai-voice-agent',
               'files': files, 'environment': '', 'service':'ai_engine'}
    monkeypatch.setattr(system, '_compose_operation_binding', lambda service:dict(binding, service=service))
    monkeypatch.setattr(system, '_compose_bound_prelude', lambda _:['set -euo pipefail', 'cd "$PROJECT_ROOT"'])
    return binding


@pytest.mark.parametrize("failure", ["none", "entitlement", "unrelated", "export", "bake"])
def test_build_start_retains_options_and_stops_on_failure(tmp_path, monkeypatch, failure):
    project = tmp_path / "project with spaces"
    (project / "scripts").mkdir(parents=True)
    shutil.copy(ROOT / "cli/internal/buildpolicy/compose-build.sh", project / "scripts/compose-build.sh")
    commands = tmp_path / "commands.jsonl"
    docker = tmp_path / "docker"
    docker.write_text(f"#!{sys.executable}\n" + '''
import json, os, sys
args = sys.argv[1:]
if args[:2] == ["compose", "version"]: sys.exit(0)
if args[:2] == ["context", "show"]: print("default"); sys.exit(0)
if args[0] == "info": print("synthetic-engine"); sys.exit(0)
if args[:2] == ["buildx", "inspect"]: print("Driver: docker\\nStatus: running"); sys.exit(0)
if "--help" in args: print("--print --allow --load"); sys.exit(0)
with open(os.environ["TEST_COMMANDS"], "a") as log:
    log.write(json.dumps(args) + "\\n")
failure = os.environ["TEST_FAILURE"]
if args[:2] == ["buildx", "bake"]:
    definition = json.load(sys.stdin)
    assert definition["args"][-1] == "local_ai_server"
    assert "--no-cache" in definition["args"]
    assert definition["args"][definition["args"].index("--build-arg") + 1] == "INCLUDE_TEST=value with spaces;$(touch injected)"
    sys.exit(4 if failure == "bake" else 0)
if "build" in args:
    if "--print" in args:
        if failure == "export":
            sys.exit(3)
        print("warning on stderr", file=sys.stderr)
        print(json.dumps({"args": args, "target": {"local_ai_server": {"network": "host"}}}))
        sys.exit(0)
    if failure == "none":
        sys.exit(0)
    print("package download failed" if failure == "unrelated" else 'additional privileges requested: pass "--allow=network.host"', file=sys.stderr)
    sys.exit(1)
assert "up" in args
assert "--no-build" in args
assert args[args.index("--pull") + 1] == "never"
''')
    docker.chmod(0o700)
    bound_fixture(monkeypatch, str(project))
    command = system._compose_service_command(
        "local_ai_server", build=True, no_cache=True, recreate=True,
        build_args=["--build-arg", "INCLUDE_TEST=value with spaces;$(touch injected)"],
    )
    env = dict(os.environ, PATH=f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
               PROJECT_ROOT=str(project), TEST_COMMANDS=str(commands), TEST_FAILURE=failure)
    result = subprocess.run(["bash", "-c", command], env=env, capture_output=True, text=True)
    assert (result.returncode == 0) == (failure in {"none", "entitlement"}), result.stdout + result.stderr
    calls = [json.loads(line) for line in commands.read_text().splitlines()]
    compose_options = ["compose", "-f", "docker-compose.yml", "-f", "docker-compose.gpu.yml", "-p", "asterisk-ai-voice-agent"]
    assert calls[0][:len(compose_options)] == compose_options
    if failure in {"entitlement", "export", "bake"}:
        exported = calls[1]
        assert exported == calls[0][:-1] + ["--print", "local_ai_server"]
    up_calls = [call for call in calls if "up" in call]
    assert len(up_calls) == int(failure in {"none", "entitlement"})
    if up_calls:
        assert up_calls[0][:len(compose_options)] == compose_options
        assert up_calls[0][-1] == "local_ai_server"
        assert "--force-recreate" in up_calls[0]
    assert not (project / "injected").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("action,exists,build_fails,ready", [
    ("start", False, False, True), ("start", False, True, True),
    ("rebuild", False, False, True), ("rebuild", True, False, True),
    ("restart", True, False, True), ("start", False, False, False),
])
async def test_wizard_engine_builds_once_before_start(monkeypatch, action, exists, build_fails, ready):
    monkeypatch.setattr(wizard, "setup_media_paths", lambda: {"success": True})
    monkeypatch.setattr(wizard.shutil, "which", lambda _: "/usr/bin/docker")
    monkeypatch.setattr(wizard.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=0))

    def get_container(_):
        if not exists:
            raise wizard.docker.errors.NotFound("missing")
        return SimpleNamespace(status="running")

    monkeypatch.setattr(wizard.docker, "from_env", lambda: SimpleNamespace(containers=SimpleNamespace(get=get_container)))
    binding = bound_fixture(monkeypatch, "/synthetic/host/project")
    calls = []

    def run(host_root, **kwargs):
        assert host_root == kwargs["env"]["PROJECT_ROOT"] == "/synthetic/host/project"
        calls.append(kwargs["command"])
        return (1, "build failed") if build_fails else (0, "ok")

    monkeypatch.setattr(system, "_run_updater_ephemeral", run)

    class HealthyClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def get(self, _):
            return SimpleNamespace(status_code=200, json=lambda: {"ready": ready, "ari_connected": ready, "transport_ok": True, "provider_ok": True})

    monkeypatch.setattr(wizard.httpx, "AsyncClient", HealthyClient)
    async def no_sleep(_):
        pass
    monkeypatch.setattr(wizard.asyncio, "sleep", no_sleep)
    result = await wizard.start_engine(action)
    assert result["success"] is (not build_fails and ready)
    if not ready:
        assert result["started"] and not result["ready"]
    builds = [call for call in calls if "compose-build.sh" in call]
    assert len(builds) == int(action == "rebuild" or not exists)
    if builds:
        assert ("--no-cache" in builds[0]) == (action == "rebuild")
        assert " up " not in builds[0]
    starts = [call for call in calls if " up " in call]
    assert len(starts) == int(not build_fails)
    if starts:
        assert "--no-build --pull never" in starts[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("rebuild,first_code", [(False, 0), (False, 1), (True, 0)])
async def test_local_wizard_uses_selected_build_path(monkeypatch, rebuild, first_code):
    monkeypatch.setattr(wizard, "setup_media_paths", lambda: {})
    monkeypatch.setattr(rebuild_jobs, "_read_env_file", lambda _: {"INCLUDE_FASTER_WHISPER": "true"} if rebuild else {})
    bound_fixture(monkeypatch, "/synthetic/project")
    calls = []

    def run(*args, **kwargs):
        calls.append(kwargs["command"])
        return (first_code, "No such image") if len(calls) == 1 else (0, "ok")

    monkeypatch.setattr(system, "_run_updater_ephemeral", run)
    result = await wizard.start_local_ai_server()
    assert result["success"]
    assert ("compose-build.sh" in calls[-1]) == (rebuild or first_code != 0)
    assert all("--no-build --pull never" in call for call in calls)


def test_rebuild_job_preserves_backend_arguments(monkeypatch):
    monkeypatch.setattr(system, "_project_host_root_from_admin_ui_container", lambda: "/synthetic/project")
    bound_fixture(monkeypatch, "/synthetic/project")
    monkeypatch.setattr(rebuild_jobs, "get_rebuild_job", lambda _: SimpleNamespace(backend="faster_whisper"))
    monkeypatch.setattr(rebuild_jobs, "_read_env_file", lambda _: {})
    monkeypatch.setattr(rebuild_jobs, "_job_output", lambda *a: None)
    monkeypatch.setattr(rebuild_jobs.threading, "Thread", lambda **k: SimpleNamespace(start=lambda: None))
    calls = []
    monkeypatch.setattr(system, "_run_updater_ephemeral", lambda *a, **k: (calls.append(k["command"]) or 0, "ok"))
    assert rebuild_jobs._run_docker_build("synthetic-job")
    assert "compose-build.sh" in calls[0]
    assert "--no-cache --build-arg INCLUDE_FASTER_WHISPER=true" in calls[0]
    assert " up " not in calls[0]


def test_updater_build_timeout_cancels_runner_and_children(tmp_path, monkeypatch):
    """Replacing Docker with a shell runner must not leave builds on timeout."""
    import time

    child_pid = tmp_path / "child.pid"
    real_popen = subprocess.Popen
    captured = []

    def launch(command, **kwargs):
        captured.append(command)
        assert kwargs["start_new_session"] is True
        return real_popen(["bash", "-c", 'sleep 60 & echo $! > "$1"; wait', "fixture", str(child_pid)], **kwargs)

    monkeypatch.setattr(system.subprocess, "Popen", launch)
    monkeypatch.setattr(system, "_write_updater_image_status", lambda **_: None)
    code, _ = system._run_docker_with_updater_status(
        ["build", "-f", "updater/Dockerfile", "."], cwd=str(tmp_path),
        timeout_sec=0.2, image="synthetic:latest", phase="building", message="fixture",
    )
    assert code == 124
    assert captured[0][0] == "bash" and captured[0][2] == "--docker-build"
    assert "--network=host" not in captured[0], "the runner owns build policy"
    monkeypatch.setattr(system.subprocess, "Popen", real_popen)
    pid = child_pid.read_text().strip()
    for _ in range(20):
        state = subprocess.run(["ps", "-o", "stat=", "-p", pid], capture_output=True, text=True).stdout.strip()
        if not state or state.startswith("Z"):
            break
        time.sleep(0.05)
    else:
        pytest.fail("timed-out runner left a live child process")


@pytest.mark.asyncio
@pytest.mark.parametrize('recovery_status', ['recovered','failed','unavailable','success'])
async def test_local_ai_build_and_recreate_share_binding_and_propagate_normal_recovery(monkeypatch,recovery_status):
    from api import local_ai
    from unittest.mock import Mock,AsyncMock
    binding={'host_root':'/fixture/operator project','project':'operator','service':'local_ai_server'}
    resolve=Mock(return_value=binding)
    monkeypatch.setattr(system,'_compose_operation_binding',resolve)
    command=Mock(return_value='bound build only')
    monkeypatch.setattr(system,'_compose_service_command',command)
    monkeypatch.setattr(system,'_run_updater_ephemeral',Mock(return_value=(0,'')))
    outcome=({'status':'success','method':'docker-compose','output':'Service recreated','health_status':'skipped','recovery_status':'not_needed','service_available':True} if recovery_status=='success' else {'status':'warning','success':False,'method':'docker-compose','recovery_status':recovery_status,'service_available':recovery_status=='recovered','message':'AVA could not start this service. Check its configuration and run the provided command on the server.','host_command':'unsafe forward recreate','inspection_command':'safe bound inspection','settings_pending':True,'remediation':'Undo the saved changes before restarting.','health_status':'not_checked','error_output':'','recovery_output':''})
    recreate=AsyncMock(return_value=outcome)
    monkeypatch.setattr(system,'_recreate_via_compose',recreate)
    monkeypatch.setattr(local_ai,'_read_env_values',lambda *a:{})
    monkeypatch.setattr(local_ai,'run_actor_io',AsyncMock())
    monkeypatch.setattr(local_ai,'_disk_build_preflight',lambda *a,**k:(True,None))
    result=await local_ai.rebuild_local_ai_server(local_ai.RebuildRequest(include_faster_whisper=True))
    resolve.assert_called_once_with('local_ai_server')
    command.assert_called_once_with('local_ai_server',build=True,build_only=True,build_args=['--build-arg','INCLUDE_FASTER_WHISPER=true'],binding=binding)
    recreate.assert_awaited_once_with('local_ai_server',binding=binding)
    if recovery_status=='success':
        assert result.success and result.phase=='complete'
    else:
        assert not result.success and result.recovery_status==recovery_status
        assert result.message==outcome['message']
        assert result.inspection_command==outcome['inspection_command'] and result.settings_pending is True
        assert result.host_command==''
        assert result.remediation==outcome['remediation']


@pytest.mark.asyncio
async def test_wizard_force_recreate_resolves_operator_network_volume_and_env(tmp_path,monkeypatch):
    import shlex
    binary=Path('/Applications/Docker.app/Contents/Resources/cli-plugins/docker-compose')
    if not binary.is_file():pytest.skip('offline Compose config binary unavailable')
    project=tmp_path/'operator project';project.mkdir()
    (project/'docker-compose.yml').write_text('services:\n  ai_engine:\n    image: invented/engine:offline\n')
    (project/'docker-compose.override.yml').write_text('services:\n  ai_engine:\n    network_mode: none\n    volumes:\n      - private_state:/fixture\n    environment:\n      EXTRA_FIXTURE: retained\nvolumes:\n  private_state:\n    name: invented_private\n')
    (project/'.env').write_text('FIXTURE_ONLY=yes\n')
    labels={'com.docker.compose.project':'operator','com.docker.compose.service':'ai_engine','com.docker.compose.project.working_dir':str(project),'com.docker.compose.project.config_files':str(project/'docker-compose.yml')+','+str(project/'docker-compose.override.yml')}
    files,signatures=system._compose_recovery_files('ai_engine',labels,str(project),str(project))
    environment,env_signatures=system._compose_environment_files('ai_engine',labels,str(project),str(project))
    binding={'host_root':str(project),'project_root':str(project),'service':'ai_engine','project':'operator','labels':labels,'files':files,'environment':environment,'signatures':signatures,'environment_signatures':env_signatures}
    monkeypatch.setattr(system,'_compose_operation_binding',lambda _:binding)
    monkeypatch.setattr(wizard,'setup_media_paths',lambda:{'success':True})
    monkeypatch.setattr(wizard.shutil,'which',lambda _:'/usr/bin/docker')
    real_run=subprocess.run
    monkeypatch.setattr(wizard.subprocess,'run',lambda *a,**k:SimpleNamespace(returncode=0))
    monkeypatch.setattr(wizard.docker,'from_env',lambda:SimpleNamespace(containers=SimpleNamespace(get=lambda _:SimpleNamespace(status='running'))))
    resolved=[]
    def dispatch(root,**kwargs):
        words=shlex.split(kwargs['command']);index=words.index('compose');end=words.index('up',index)
        assert '--force-recreate' in words and root==str(project)
        config=tmp_path/'empty-docker-config';config.mkdir(exist_ok=True)
        env=dict(os.environ,DOCKER_HOST='unix:///private/tmp/nonexistent-fixture.sock',DOCKER_CONFIG=str(config))
        for key in ['DOCKER_CONTEXT','COMPOSE_FILE','COMPOSE_PROJECT_NAME','COMPOSE_PROFILES']:env.pop(key,None)
        p=real_run([str(binary),*words[index+1:end],'config','--format','json'],cwd=project,env=env,capture_output=True,text=True)
        assert p.returncode==0,p.stderr
        resolved.append(json.loads(p.stdout));return 0,'synthetic no-dispatch'
    monkeypatch.setattr(system,'_run_updater_ephemeral',dispatch)
    class NotReady:
        async def __aenter__(self):return self
        async def __aexit__(self,*a):pass
        async def get(self,_):return SimpleNamespace(status_code=503,json=lambda:{'ready':False,'ari_connected':False,'transport_ok':True,'provider_ok':False})
    monkeypatch.setattr(wizard.httpx,'AsyncClient',lambda **kw:NotReady())
    async def no_sleep(_):pass
    monkeypatch.setattr(wizard.asyncio,'sleep',no_sleep)
    result=await wizard.start_engine('restart')
    assert result['started'] and not result['ready'] and not result['success']
    assert len(resolved)==1
    service=resolved[0]['services']['ai_engine']
    assert service['network_mode']=='none'
    assert service['environment']['EXTRA_FIXTURE']=='retained'
    assert service['volumes'][0]['source']=='private_state'
    assert resolved[0]['volumes']['private_state']['name']=='invented_private'


@pytest.mark.asyncio
@pytest.mark.parametrize('recovery_status',['recovered','failed','unavailable','success'])
async def test_model_switch_does_not_claim_success_after_normal_recovery_and_restores_saved_settings(monkeypatch,recovery_status):
    from api import local_ai,config
    from unittest.mock import AsyncMock
    monkeypatch.setattr(local_ai,'_read_env_values',lambda *a:{})
    monkeypatch.setattr(config,'_read_merged_config_dict',lambda:{})
    actor=AsyncMock(return_value={})
    monkeypatch.setattr(local_ai,'run_actor_io',actor)
    class StatusWS:
        async def __aenter__(self):return self
        async def __aexit__(self,*a):pass
        async def send(self,_):pass
        async def recv(self):return json.dumps({'type':'status_response','status':'ok','tts_backend':'piper','models':{'tts':{'loaded':True,'path':'/invented/fixture.onnx'}}})
    attempts=[]
    def no_remote(*a,**kw):
        attempts.append(True)
        if recovery_status=='success' and len(attempts)>1:return StatusWS()
        raise OSError('synthetic offline WS refusal')
    monkeypatch.setattr(local_ai.websockets,'connect',no_remote)
    import settings
    monkeypatch.setattr(settings,'get_setting',lambda key,default=None:None if key=='LOCAL_WS_AUTH_TOKEN' else default)
    outcome={'status':'warning','success':False,'method':'docker-compose','recovery_status':recovery_status,'service_available':recovery_status=='recovered','message':'AVA could not start this service. Check its configuration and run the provided command on the server.','host_command':'unsafe forward recreate','inspection_command':'safe bound inspection','settings_pending':True,'remediation':'Undo the saved changes before restarting.','health_status':'not_checked','error_output':'','recovery_output':''}
    if recovery_status=='success':outcome={'status':'success','method':'docker-compose','output':'Service recreated','health_status':'skipped','recovery_status':'not_needed','service_available':True}
    recreate=AsyncMock(return_value=outcome)
    monkeypatch.setattr(system,'_recreate_via_compose',recreate)
    result=await local_ai._switch_model(local_ai.SwitchModelRequest(model_type='tts',backend='piper',model_path='/invented/fixture.onnx',force_incompatible_apply=True))
    if recovery_status=='success':
        assert result.success
        assert not any(call.args[0] is local_ai._restore_env_file for call in actor.await_args_list)
    else:
        assert not result.success and result.requires_restart
        assert result.message==outcome['message']
        assert result.inspection_command==outcome['inspection_command']
        assert result.settings_pending is None
        assert 'attempted to undo' in result.remediation
        assert outcome['host_command'] not in result.message+result.remediation
        assert any(call.args[0] is local_ai._restore_env_file for call in actor.await_args_list)
    recreate.assert_awaited_once_with('local_ai_server')


@pytest.mark.parametrize('exit_code',[0,17])
def test_rebuild_job_keeps_one_bound_host_and_nonzero_build_is_not_success(monkeypatch,exit_code):
    from unittest.mock import Mock
    binding={'host_root':'/fixture/operator root','service':'local_ai_server'}
    resolve=Mock(return_value=binding)
    monkeypatch.setattr(system,'_compose_operation_binding',resolve)
    monkeypatch.setattr(system,'_project_host_root_from_admin_ui_container',lambda:'/wrong/unbound/root')
    command=Mock(return_value='bound build only')
    monkeypatch.setattr(system,'_compose_service_command',command)
    run=Mock(return_value=(exit_code,'synthetic build output'))
    monkeypatch.setattr(system,'_run_updater_ephemeral',run)
    monkeypatch.setattr(rebuild_jobs,'get_rebuild_job',lambda _:SimpleNamespace(backend='faster_whisper'))
    monkeypatch.setattr(rebuild_jobs,'_read_env_file',lambda _:{})
    monkeypatch.setattr(rebuild_jobs,'_job_output',lambda *a:None)
    monkeypatch.setattr(rebuild_jobs.threading,'Thread',lambda **k:SimpleNamespace(start=lambda:None))
    assert rebuild_jobs._run_docker_build('synthetic-job') is (exit_code==0)
    resolve.assert_called_once_with('local_ai_server')
    command.assert_called_once_with('local_ai_server',build=True,build_only=True,no_cache=True,build_args=['--build-arg','INCLUDE_FASTER_WHISPER=true'],binding=binding)
    run.assert_called_once_with(binding['host_root'],env={'PROJECT_ROOT':binding['host_root']},command='bound build only',timeout_sec=1800)


def test_nonzero_build_worker_never_acknowledges_completion_or_runs_new_service(tmp_path,monkeypatch):
    from unittest.mock import Mock
    from services import config_state,env_writes
    monkeypatch.setattr(rebuild_jobs,'PROJECT_ROOT',str(tmp_path))
    monkeypatch.setattr(rebuild_jobs,'_backup_env_file',lambda:None)
    monkeypatch.setattr(env_writes,'upsert_env_vars',Mock())
    monkeypatch.setattr(env_writes,'rollback_env_file',Mock())
    monkeypatch.setattr(config_state,'read_file',lambda _:b'synthetic')
    monkeypatch.setattr(rebuild_jobs,'_run_docker_build',Mock(return_value=False))
    up=Mock();verify=Mock();finish=Mock();progress=Mock()
    monkeypatch.setattr(rebuild_jobs,'_run_docker_up',up)
    monkeypatch.setattr(rebuild_jobs,'_verify_backend_loaded',verify)
    monkeypatch.setattr(rebuild_jobs,'_job_finish',finish)
    monkeypatch.setattr(rebuild_jobs,'_job_set_progress',progress)
    monkeypatch.setattr(rebuild_jobs,'_job_output',lambda *a:None)
    rebuild_jobs._rebuild_worker('synthetic-job','faster_whisper')
    up.assert_not_called();verify.assert_not_called()
    finish.assert_called_once_with('synthetic-job',completed=False,error='Docker build failed',rolled_back=True)
    assert not any(call.kwargs.get('phase')=='done' for call in progress.call_args_list)
    env_writes.rollback_env_file.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("structured", [False, True])
async def test_wizard_preserves_verified_binding_refusal_and_host_guidance(monkeypatch, structured):
    from fastapi import HTTPException
    from unittest.mock import Mock
    monkeypatch.setattr(wizard,'setup_media_paths',lambda:{'success':True})
    monkeypatch.setattr(wizard.shutil,'which',lambda _:'/usr/bin/docker')
    monkeypatch.setattr(wizard.subprocess,'run',lambda *a,**kw:SimpleNamespace(returncode=0))
    monkeypatch.setattr(wizard.docker,'from_env',lambda:SimpleNamespace(containers=SimpleNamespace(get=lambda _:SimpleNamespace(status='running'))))
    detail="The selected Compose file is missing. No service was changed. On the host run: cd '/srv/operator project' && docker compose -p operator -f docker-compose.yml -f reviewed/custom.yml ps ai_engine"
    if structured:
        detail={"message":"The original image tag could not be verified.","inspection_command":"safe bound inspection","remediation":"Check saved image identity before retrying."}
    refused=HTTPException(409,detail)
    def resolve(_):raise refused
    monkeypatch.setattr(system,'_compose_operation_binding',resolve)
    run=Mock();monkeypatch.setattr(system,'_run_updater_ephemeral',run)
    with pytest.raises(HTTPException) as caught:await wizard.start_engine('restart')
    assert caught.value is refused and caught.value.detail==detail
    run.assert_not_called()
