"""Opt-in old Admin command contracts against the packaged shell and compiled CLI.

One disposable offline Linux runtime supplies Bash/Git/Python/jq/flock. The real
CLI is compiled from this checkout; only Docker's responses/actions are synthetic.
There is no socket or host bind. This is not an installed upgrade or image build.
"""
import base64
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
from types import SimpleNamespace
from unittest.mock import MagicMock
import uuid

import pytest
from fastapi import HTTPException

from api import system


ROOT = Path(__file__).resolve().parents[3]
IMAGE = os.environ.get('U1_CONTRACT_IMAGE')

# The fixed fake daemon has a functioning Compose/build interface, but an
# unsupported storage backend. Actual CLI capacity checking must refuse detached
# run/rollback before checkout/build/restart. Git and plan JSON are never canned.
DOCKER = r'''#!/usr/bin/env python3
import json,os,pathlib,sys
a=sys.argv[1:]
p=pathlib.Path('/contract')
with (p/'docker-calls.jsonl').open('a') as f:f.write(json.dumps(a)+'\n')
if a==['context','show']:print('synthetic-context')
elif a[:2]==['info','--format']:
 print('synthetic-daemon' if a[2]=='{{.ID}}' else json.dumps({'ID':'synthetic-daemon','ServerVersion':'28.0.0','Driver':'synthetic-unsupported'}))
elif a[:2]==['buildx','inspect']:print('Name: default\nDriver: docker\nNodes:\nStatus: running')
elif a[:3]==['buildx','bake','--help']:print('--allow --load')
elif a[:2]==['compose','version']:print('Docker Compose version v5.5.1')
elif a and a[0]=='compose':
 if '--help' in a:print('--print')
 elif 'up' in a:
  if a[-1]=='local_ai_server' and not (p/'local-start-failed').exists():
   (p/'local-start-failed').touch();print('No such image: synthetic',file=sys.stderr);sys.exit(1)
  if (p/'fail-recreate').exists() and '--force-recreate' in a and not any('recreate-recovery' in x for x in a):
   print('synthetic replacement refused',file=sys.stderr);sys.exit(1)
  print('synthetic Compose action accepted')
 elif 'build' in a:print('synthetic selected image build accepted')
 else:sys.exit(91)
else:sys.exit(92)
'''

EXECUTE = r'''
import base64,json,os,pathlib,subprocess,sys
p=json.load(sys.stdin); root=pathlib.Path(p['root'])
for name,data in p['files'].items():
 path=root/name
 assert path.is_relative_to(root) and '..' not in pathlib.PurePosixPath(name).parts
 path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(base64.b64decode(data))
flag=pathlib.Path('/contract/fail-recreate')
flag.touch() if p['fail_recreate'] else flag.unlink(missing_ok=True)
env={**os.environ,**p['env'],'PATH':'/contract/bin:'+os.environ['PATH'],
 'GIT_CONFIG_GLOBAL':'/dev/null','GIT_CONFIG_NOSYSTEM':'1','GIT_ALLOW_PROTOCOL':'file'}
cmd=['bash','-lc',p['command']] if p['command'] else ['/usr/local/bin/aava-update-runner']
# Login Bash resets PATH in this retained runtime; its fixed Docker shim lives
# in /usr/local/bin, exactly where the packaged Docker command is selected.
r=subprocess.run(cmd,cwd=root,env=env,capture_output=True,text=True,timeout=25)
jobs={path.name:path.read_text() for path in (root/'.agent/updates/jobs').glob('*.json')}
print(json.dumps({'code':r.returncode,'out':r.stdout,'err':r.stderr,'jobs':jobs}))
'''


def git(root, *args):
    return subprocess.check_output(['git', '-C', str(root), *args], text=True).strip()


@pytest.mark.skipif(not IMAGE, reason='requires retained offline Linux command-contract image')
@pytest.mark.asyncio
async def test_all_fourteen_legacy_admin_helper_callsite_contracts(tmp_path, monkeypatch):
    monkeypatch.setenv('GIT_CONFIG_GLOBAL', os.devnull)
    monkeypatch.setenv('GIT_CONFIG_NOSYSTEM', '1')
    monkeypatch.setenv('GIT_ALLOW_PROTOCOL', 'file')
    root = tmp_path / 'project'
    root.mkdir()
    git(root, 'init', '-b', 'main')
    git(root, 'config', 'user.name', 'Synthetic')
    git(root, 'config', 'user.email', 'fixture')
    for rel in ['scripts/compose-build.sh', 'cli/internal/buildpolicy/compose-build.sh', 'docker-compose.yml']:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes((ROOT / rel).read_bytes())
    (root / 'README.md').write_text('synthetic baseline\n')
    git(root, 'add', '.')
    git(root, 'commit', '-m', 'synthetic baseline')
    before = git(root, 'rev-parse', 'HEAD')
    git(root, 'tag', 'v7.7.5')
    (root / 'README.md').write_text('synthetic target\n')
    (root / 'CHANGELOG.md').write_text('## [7.7.6]\n\n- Synthetic contract target.\n')
    git(root, 'add', '.')
    git(root, 'commit', '-m', 'synthetic target')
    target = git(root, 'rev-parse', 'HEAD')
    git(root, 'tag', 'v7.7.6')
    origin = tmp_path / 'origin.git'
    git(root, 'clone', '--bare', '--no-hardlinks', str(root), str(origin))
    git(root, 'remote', 'add', 'origin', str(origin))
    git(root, 'reset', '--hard', before)

    agent = tmp_path / 'agent'
    subprocess.run(['go', 'build', '-o', str(agent), './cmd/agent'], cwd=ROOT / 'cli',
        env={**os.environ, 'GOOS':'linux', 'GOARCH':'amd64', 'CGO_ENABLED':'0',
             'GOPROXY':'off', 'GOSUMDB':'off', 'GOTOOLCHAIN':'local',
             'GOFLAGS':'-mod=readonly'}, check=True, timeout=120)
    docker = ['docker', '--context', os.environ.get('U1_DOCKER_CONTEXT', 'desktop-linux')]
    image_id = subprocess.check_output([*docker,'image','inspect',IMAGE,'--format','{{.Id}}'],text=True,timeout=10).strip()
    name = 'ava-legacy-contract-' + uuid.uuid4().hex
    subprocess.run([*docker, 'run', '--pull=never', '--rm', '-d', '--network', 'none',
                    '--platform', 'linux/amd64', '--user', '0', '--name', name,
                    '--entrypoint', 'sleep', IMAGE, '180'], check=True, capture_output=True, timeout=20)
    calls = []
    queued = []
    fail_recreate = False
    try:
        proof = subprocess.check_output([*docker,'inspect','--format',
            '{{json .HostConfig.NetworkMode}}|{{json .HostConfig.Binds}}|{{.Image}}|{{json .Mounts}}',name],text=True,timeout=10).strip().split('|')
        assert json.loads(proof[0]) == 'none' and json.loads(proof[1]) in (None, [])
        assert proof[2] == image_id
        assert all(mount['Type'] != 'bind' and mount['Destination'] != '/var/run/docker.sock' for mount in json.loads(proof[3]))
        archive = io.BytesIO()
        def owned(info):
            info.uid = info.gid = 0
            info.uname = info.gname = ''
            return info
        with tarfile.open(fileobj=archive, mode='w') as tar:
            for path in (root, origin):
                tar.add(path, arcname=str(path).lstrip('/'), filter=owned)
            for path, destination in [
                (agent, 'usr/local/bin/agent'),
                (ROOT/'updater/run.sh', 'usr/local/bin/aava-update-runner'),
                (ROOT/'updater/runtime_evidence.py', 'usr/local/lib/aava-update-runtime-evidence.py'),
                (ROOT/'admin_ui/backend/services/rollback_guidance.py', 'usr/local/lib/aava-rollback-guidance.py'),
                (ROOT/'cli/internal/buildpolicy/compose-build.sh', 'usr/local/bin/aava-compose-build'),
            ]:
                tar.add(path, arcname=destination, filter=owned)
            data = DOCKER.encode()
            info = tarfile.TarInfo('usr/local/bin/docker')
            info.size, info.mode = len(data), 0o755
            tar.addfile(info, io.BytesIO(data))
        subprocess.run([*docker, 'exec', '-i', name, 'bash', '-c',
                        'mkdir /contract; tar -xf - -C /; chmod +x /usr/local/bin/agent /usr/local/bin/aava-update-runner'],
                       input=archive.getvalue(), check=True, capture_output=True, timeout=20)

        def execute(host, *, env, command=None, capture_stderr=True, **options):
            assert host == str(root) and env['PROJECT_ROOT'] == str(root)
            files = {}
            for pattern in ['.agent/updates/jobs/*.json', '.agent/recreate-recovery/*.yml']:
                for path in root.glob(pattern):
                    files[str(path.relative_to(root))] = base64.b64encode(path.read_bytes()).decode()
            result = subprocess.run([*docker, 'exec', '-i', name, 'python3', '-c', EXECUTE],
                input=json.dumps({'root':str(root),'env':env,'command':command,'files':files,
                                  'fail_recreate':fail_recreate}), capture_output=True, text=True, timeout=35)
            assert result.returncode == 0, result.stderr
            reply = json.loads(result.stdout)
            calls.append({'command':command,'env':env,'code':reply['code']})
            for job_name, text in reply['jobs'].items():
                assert len(job_name) == 37 and job_name.endswith('.json')
                path = root / '.agent/updates/jobs' / job_name
                path.parent.mkdir(parents=True,exist_ok=True)
                path.write_text(text)
            output = reply['out'] + (reply['err'] if capture_stderr or reply['code'] else '')
            return reply['code'], output

        client = MagicMock()
        client.info.return_value = {'ID':'synthetic-daemon'}
        client.containers.run.side_effect = lambda *args, **kwargs: queued.append(kwargs)
        monkeypatch.setenv('PROJECT_ROOT', str(root))
        monkeypatch.setenv('GIT_CONFIG_GLOBAL', os.devnull)
        monkeypatch.setenv('GIT_CONFIG_NOSYSTEM', '1')
        monkeypatch.setattr(system, '_project_host_root_from_admin_ui_container', lambda: str(root))
        monkeypatch.setattr(system, '_docker_sock_host_path_from_admin_ui_container', lambda: '/synthetic.sock')
        monkeypatch.setattr(system, '_current_project_head_sha', lambda: before)
        monkeypatch.setattr(system, '_ensure_updater_image_for_ref', lambda *args, **kwargs: 'synthetic:runtime')
        monkeypatch.setattr(system, '_run_updater_ephemeral', execute)
        monkeypatch.setattr(system.docker, 'from_env', lambda **kwargs: client)
        monkeypatch.setattr(system, '_compose_files_flags_for_service', lambda service: '')
        async def idle():
            return {'active_calls':0,'reachable':True}
        monkeypatch.setattr(system, '_check_active_calls', idle)

        # Six old service callsites, including fast-start image absence and the
        # real nested recreate recovery command. Only Docker effects are fake.
        assert (await system.start_container('local_ai_server'))['status'] == 'success'
        assert (await system.start_container('ai_engine'))['status'] == 'success'
        assert (await system._start_via_compose('ai_engine', {'ai_engine':'ai_engine'}))['status'] == 'success'
        previous = MagicMock(id='old', status='running')
        previous.attrs = {'Config':{'Image':'synthetic-engine:previous','Env':['TZ=UTC']}}
        previous.image.tag.return_value = True
        replacement = SimpleNamespace(id='new',status='running',reload=lambda:None)
        client.images.get.return_value.tag.return_value = True
        sequence = iter([previous,replacement,replacement])
        monkeypatch.setattr(system, '_find_compose_service_container', lambda *args: next(sequence))
        assert (await system._recreate_via_compose('ai_engine', health_check=False))['status'] == 'success'
        fail_recreate = True
        sequence = iter([previous,None,replacement])
        with pytest.raises(HTTPException) as recovered:
            await system._recreate_via_compose('ai_engine', health_check=False)
        assert recovered.value.detail['recovery_status'] == 'recovered'
        # The normal recreate callsite executes twice; its second execution
        # fails, then the sixth unique service callsite performs recovery.
        assert len(calls) == 7 and sum(row['code'] != 0 for row in calls) == 2
        fail_recreate = False

        # Five real Git reader commands: local status, tags, relation, changelog
        # and branches, against a file-only bare origin with real commits/tags.
        status = await system.updates_status(check_remote=True,build_updater=True,force=True)
        assert status.local['head_sha'] == before and status.remote['latest_tag'] == 'v7.7.6'
        assert status.update_available is True and 'Synthetic contract target' in status.changelog_latest
        assert len(calls) == 11
        assert 'main' in (await system.updates_branches()).branches
        assert len(calls) == 12

        # Twelfth ephemeral callsite: the actual shell execs this checkout's
        # compiled CLI. stdout is genuine JSON; no canned Git/CLI plan response.
        preview = await system.updates_plan(ref='v7.7.6',include_ui=True,checkout=False,local_changes='abort')
        assert preview.plan['old_sha'] == before and preview.plan['new_sha'] == target
        assert preview.plan['relation'] == 'behind' and not preview.plan['compose_changed']
        assert len(calls) == 13  # normal recreate was deliberately exercised twice

        # Both detached launch contracts execute the unmodified imported runner
        # and compiled preflight. Refusal is intentional; no Compose action runs.
        launched = await system.updates_run(system.UpdateRunRequest(ref='v7.7.6',include_ui=True,local_changes='abort',update_cli_host=False))
        docker_actions_before = subprocess.check_output([*docker,'exec',name,'cat','/contract/docker-calls.jsonl'],text=True,timeout=10).splitlines()
        assert len(queued) == 1 and queued[-1]['environment']['AAVA_UPDATE_MODE'] == 'run'
        assert queued[-1]['name'] == 'aava-update-' + launched.job_id[:12]
        assert queued[-1]['auto_remove'] is True and queued[-1]['detach'] is True
        assert queued[-1]['volumes'][str(root)] == {'bind':str(root),'mode':'rw'}
        code, output = execute(str(root),env=queued[-1]['environment'])
        # The compiled Cobra entrypoint maps its returned preflight error to1;
        # the embedded Python probe's internal refusal code is2.
        assert code == 1 and 'storage driver is not covered' in output, output
        state = json.loads((root/'.agent/updates/jobs'/f'{launched.job_id}.json').read_text())
        assert state['failed_stage'] == 'resource_preflight' and state['status'] == 'failed'
        source = 'e'*32
        (root/'.agent/updates/jobs'/f'{source}.json').write_text(json.dumps({
            'job_id':source,'status':'failed','pre_update_sha':before,'pre_update_branch':'main',
            'backup_dir_rel':'.agent/update-backups/'+source,'include_ui':True,'update_cli_host':False}))
        restored = await system.updates_rollback(system.UpdateRollbackRequest(from_job_id=source))
        assert len(queued) == 2 and queued[-1]['environment']['AAVA_UPDATE_MODE'] == 'rollback'
        assert queued[-1]['name'] == 'aava-rollback-' + restored.job_id[:12]
        assert queued[-1]['auto_remove'] is True and queued[-1]['detach'] is True
        assert queued[-1]['environment']['AAVA_UPDATE_ROLLBACK_FROM_JOB'] == source
        code, output = execute(str(root),env=queued[-1]['environment'])
        assert code == 1 and 'storage driver is not covered' in output, output
        state = json.loads((root/'.agent/updates/jobs'/f'{restored.job_id}.json').read_text())
        assert state['failed_stage'] == 'resource_preflight' and state['status'] == 'failed'
        assert git(root,'rev-parse','HEAD') == before
        assert not (root/'.agent/update-backups').exists()
        docker_actions_after = subprocess.check_output([*docker,'exec',name,'cat','/contract/docker-calls.jsonl'],text=True,timeout=10).splitlines()
        detached_actions = [json.loads(line) for line in docker_actions_after[len(docker_actions_before):]]
        assert detached_actions and all(args[0] in {'info','buildx'} for args in detached_actions)
        print(json.dumps({'unique_legacy_callsites':14,'service_executions':7,'git_readers':5,
            'plan_executions':2,'detached_refusals':2,'runtime_image_id':image_id,
            'network':'none','host_binds':False,'docker_socket':False,'checkout_changed':False,
            'detached_build_restart_actions':False}))
    finally:
        removed = subprocess.run([*docker,'rm','-f',name],capture_output=True,text=True,timeout=15)
        assert removed.returncode == 0, 'Owned contract runtime cleanup was not confirmed'
        print('Owned contract runtime removed; no external child was launched.')
