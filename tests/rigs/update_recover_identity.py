"""Disposable first-hop build-identity boundary using the target recovery script.

Actual v7.7.5 source, actual target CLI bootstrap, normal Compose build/recreate.
Only Admin runs; engine/LocalAI and provider calls are absent. --skip-check is
fixture-only: this qualifies build identity, not calls or owner box acceptance.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import time
from urllib.error import URLError
from urllib.request import urlopen


def qualify(args):
    if os.geteuid()!=0 or not os.sys.platform.startswith('linux'):
        raise RuntimeError('Requires a disposable native Linux Docker runner as root')
    source=Path(args.source_repo).resolve()
    output=Path(args.output).resolve();output.parent.mkdir(parents=True,exist_ok=True)
    log=output.with_suffix('.log')
    facts={'schema_version':1,'passed':False,'phase':'setup',
           'scope':'recovery bootstrap and Admin build identity; no engine, calls or providers'}
    area=Path(tempfile.mkdtemp(prefix='ava-recover-identity-',dir='/tmp'))
    install=area/'installation';origin=area/'origin.git';script=area/'target-recovery.sh'
    project='identity-'+area.name.rsplit('-',1)[-1]
    image='ava-admin-identity:'+project
    compose=install/'docker-compose.identity-rig.yml'
    compose_args=['docker','compose','--project-directory',str(install),'-p',project,'-f',str(compose)]
    def run(*command,timeout=180):
        result=subprocess.run(command,capture_output=True,text=True,timeout=timeout)
        with log.open('a') as stream:
            stream.write(result.stdout);stream.write(result.stderr)
        if result.returncode:
            raise RuntimeError('fixture command failed '+str(result.returncode)+': '+result.stderr[-4096:])
        return result.stdout.strip()
    def git(path,*command):
        return run('git','-c','safe.directory='+str(path),'-C',str(path),*command)
    def identity(container_or_image, running=False):
        text=run('docker',*(['exec',container_or_image,'cat'] if running else
            ['run','--rm','--pull=never','--network=none','--entrypoint','cat',container_or_image]),'/app/upgrade_prep_tool_identity.json')
        return json.loads(text)
    try:
        info=json.loads(run('docker','info','--format','{{json .}}'))
        if info.get('OSType')!='linux' or any(x in info.get('OperatingSystem','').lower() for x in ('desktop','orbstack')):
            raise RuntimeError('Native Linux Docker required')
        if subprocess.run(['docker','inspect','admin_ui'],capture_output=True).returncode==0:
            raise RuntimeError('Refusing a daemon with an existing admin_ui container')
        target=git(source,'rev-parse','HEAD');facts['target_commit']=target
        run('git','-c','safe.directory='+str(source),'clone','--bare','--no-local',str(source),str(origin))
        git(origin,'update-ref','refs/heads/release/7.7',target)
        # The mirror need not carry public release tags. Fetch only this fixed
        # source tag into the disposable origin; never alter the CI checkout.
        try:old=git(origin,'rev-parse','--verify','v7.7.5^{commit}')
        except RuntimeError:
            git(origin,'fetch','--depth=1','https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk.git',
                'refs/tags/v7.7.5:refs/tags/v7.7.5')
            old=git(origin,'rev-parse','--verify','v7.7.5^{commit}')
        facts['source_commit']=old
        run('git','clone','--no-local',str(origin),str(install))
        git(install,'checkout','-B','source-7.7.5',old)
        # The fetched target copy is used externally; the old on-disk copy is
        # deliberately retained until the normal updater checks out its target.
        script.write_text(git(origin,'show',target+':scripts/update-recover.sh')+'\n')
        facts['target_script_sha256']=hashlib.sha256(script.read_bytes()).hexdigest()
        assert script.read_bytes()!=(install/'scripts/update-recover.sh').read_bytes()
        with (install/'.git/info/exclude').open('a') as exclusions:
            exclusions.write('\n/docker-compose.identity-rig.yml\n')
        install.chmod(0o2775);os.chown(install,0,1000)
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
        (install/'.env').write_text('JWT_SECRET=synthetic-recovery-identity-fixture-secret\n'
            +'UVICORN_HOST=127.0.0.1\nUVICORN_PORT='+str(port)+'\n'
            +'HOST_PROJECT_ROOT='+str(install)+'\nCOMPOSE_PROJECT_NAME='+project+'\n'
            +'COMPOSE_FILE='+compose.name+'\n')
        compose.write_text(json.dumps({'services':{'admin_ui':{
            'image':image,'container_name':'admin_ui','network_mode':'host',
            'build':{'context':'.','dockerfile':'admin_ui/Dockerfile','network':'host',
                'args':{'AAVA_BUILD_COMMIT':'${AAVA_BUILD_COMMIT:-}','AAVA_BUILD_VERSION':'${AAVA_BUILD_VERSION:-}'}},
            'env_file':['.env'],'environment':{'PROJECT_ROOT':'/app/project','HOST_PROJECT_ROOT':str(install)},
            'volumes':[str(install)+':/app/project',str(install)+'/data:/app/data','/var/run/docker.sock:/var/run/docker.sock']}}}))
        facts['phase']='unqualified_baseline'
        # This reproduces the old builder's empty metadata; it is fixture setup,
        # not an extra recovery rebuild. The post-hop build must be the CLI's.
        run('docker','build','-t',image,'-f',str(source/'admin_ui/Dockerfile'),
            '--build-arg','AAVA_BUILD_COMMIT=','--build-arg','AAVA_BUILD_VERSION=',str(source),timeout=1800)
        assert identity(image)=={},'Fixture must start with an unavailable immutable descriptor'
        facts['baseline_descriptor']={}
        seed=source/'admin_ui/backend/tests/rigs/prepare8_packaged.py'
        run('docker','run','--rm','--pull=never','-e','PROJECT_ROOT=/app/project',
            '-v',str(install)+':/app/project','-v',str(seed)+':/rig.py:ro',image,
            'python','/rig.py','seed','/app/project')
        # Seed only runtime stores/accounts. Preserve the real old tracked YAML.
        git(install,'checkout','--','config/ai-agent.yaml')
        assert git(install,'diff','--name-only','HEAD','--')==''
        run(*compose_args,'up','-d','--no-build','--pull','never','admin_ui')
        for attempt in range(120):
            try:
                with urlopen('http://127.0.0.1:'+str(port)+'/health',timeout=2) as response:
                    if response.status==200:break
            except (URLError,TimeoutError):pass
            time.sleep(.5)
        else:raise RuntimeError('Baseline Admin did not start')
        assert identity('admin_ui',running=True)=={}
        agent=area/'bin/agent';agent.parent.mkdir()
        # The old installed command is not relied on or invoked by this route.
        agent.write_text('#!/bin/sh\necho stale-agent-must-not-run >&2\nexit 99\n');agent.chmod(0o755)
        facts['phase']='target_script_bootstrap_and_update'
        run('bash',str(script),'--repo',str(install),'--ref','release/7.7','--agent-bin',str(agent),
            '--include-ui','--local-changes','abort','--no-repair','--yes','--skip-check',timeout=2400)
        assert agent.read_bytes()[:4]==b'\x7fELF','Target CLI was not actually bootstrapped'
        assert git(install,'rev-parse','HEAD')==target
        expected_path=area/'expected.json'
        run('python3',str(install/'scripts/build_prepare8_identity.py'),'--root',str(install),
            '--source-commit',target,'--release','7.7.6','--output',str(expected_path))
        expected=json.loads(expected_path.read_text());actual=identity('admin_ui',running=True)
        assert actual and actual==expected,'Running Admin lacks the exact qualified target descriptor'
        assert len(actual['modules_sha256'])==7
        facts.update(passed=True,phase='complete',descriptor=actual,
            admin_image=run('docker','inspect','admin_ui','--format','{{.Image}}'),
            actual_cli_sha256=hashlib.sha256(agent.read_bytes()).hexdigest(),
            fixture_skip_check=True)
        print(json.dumps({'passed':True,'qualified_descriptor':True,'modules':7,'target_commit':target}))
    except BaseException as error:
        facts['error']=str(error)[-4096:]
        raise
    finally:
        # Only this fixture project, image tag and temporary files are removed.
        if compose.exists():subprocess.run([*compose_args,'down','--remove-orphans'],capture_output=True,timeout=120)
        subprocess.run(['docker','image','rm',image],capture_output=True,timeout=120)
        output.write_text(json.dumps(facts,indent=2)+'\n')
        shutil.rmtree(area)


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--source-repo',default=str(Path(__file__).resolve().parents[2]))
    parser.add_argument('--output',required=True)
    qualify(parser.parse_args())
