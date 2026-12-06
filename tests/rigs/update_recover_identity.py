"""Disposable native recovery boundaries: refused 7.7.7 crossing and 8-to-8 identity.

Real released 7.7.7 without Prepare must refuse before source/application/container
mutation. A truthful 8.0 source/image baseline then exercises target CLI bootstrap,
full supported rebuild, Admin identity and writer handoff. The negative leg also
runs the packaged synthetic Engine observer with an empty SessionStore; no ARI,
calls or providers. The positive leg runs only Admin. --skip-check skips post-update engine health only.
Successful 7-to-8 preparation and migration require separate operator qualification.
"""
import argparse
import hashlib
import json
import os
import selectors
from pathlib import Path
import shutil
import socket
import stat
import sqlite3
import subprocess
import tempfile
import time
from urllib.error import URLError, HTTPError
from urllib.request import urlopen, Request
from urllib.parse import urlencode


BASELINE_REF = 'v7.7.7'
BASELINE_COMMIT = 'f9fe1ff72e965af9d472dc8c9d1091a41bbb599a'
INCOMING_MAIN_COMMIT = 'b5713907f578fb89f59111822e213022d487b23a'
EIGHT_BASELINE_COMMIT = 'b08dab360510c96555860acd4ba4762e22d27817'
FIXTURE_AVAILABILITY_TAG = 'v8.0.0-rc0'
TARGET_REF = 'fixture/identity-target'
PUBLIC_SOURCE = 'https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk.git'


def select_baseline(git, origin):
    try:
        observed = git(origin,'rev-parse','--verify',BASELINE_REF+'^{commit}')
    except RuntimeError:
        git(origin,'fetch','--depth=3',PUBLIC_SOURCE,'refs/tags/'+BASELINE_REF+':refs/tags/'+BASELINE_REF)
        observed = git(origin,'rev-parse','--verify',BASELINE_REF+'^{commit}')
    if observed != BASELINE_COMMIT:
        raise RuntimeError('Released baseline tag does not match the pinned commit')
    try:
        git(origin,'merge-base','--is-ancestor',BASELINE_COMMIT,INCOMING_MAIN_COMMIT)
    except RuntimeError:
        git(origin,'fetch','--depth=3',PUBLIC_SOURCE,INCOMING_MAIN_COMMIT)
        git(origin,'merge-base','--is-ancestor',BASELINE_COMMIT,INCOMING_MAIN_COMMIT)
    return observed


def target_recovery_script_bytes(origin, target):
    if len(target)!=40 or any(c not in '0123456789abcdef' for c in target):
        raise RuntimeError('An exact target Git commit is required')
    return subprocess.check_output(['git','-c','safe.directory='+str(origin),'-C',str(origin),
        'show',target+':scripts/update-recover.sh'])


def verify_external_target_script(script, install, expected):
    external=script.resolve();checkout=install.resolve()
    if script.is_symlink() or external==checkout or checkout in external.parents:
        raise RuntimeError('Target recovery script must be outside the checkout')
    observed=script.read_bytes()
    if observed!=expected:
        raise RuntimeError('External recovery script differs from the actual target Git tree')
    return {'target_script_external':True,
        'target_script_sha256':hashlib.sha256(observed).hexdigest(),
        'baseline_content_identical':observed==(install/'scripts/update-recover.sh').read_bytes()}


def select_eight_baseline(git, origin, target):
    observed = git(origin, 'rev-parse', '--verify', EIGHT_BASELINE_COMMIT+'^{commit}')
    if observed != EIGHT_BASELINE_COMMIT:
        raise RuntimeError('8.0 baseline does not match the pinned public ancestor')
    # No network fallback: checkout must include the actual public ancestor.
    result = subprocess.run(['git', '-c', 'safe.directory='+str(origin), '-C', str(origin),
                             'merge-base', '--is-ancestor', observed, target],
                            capture_output=True, text=True)
    if result.returncode == 1:
        raise RuntimeError('8.0 baseline ' + observed + ' is not an ancestor of the target ' + target
                           + '; re-pin EIGHT_BASELINE_COMMIT to a public commit of main')
    if result.returncode:
        raise RuntimeError('fixture command failed '+str(result.returncode)+': '+result.stderr[-4096:])
    return observed


def create_fixture_availability_tag(git, source, origin, target):
    if source.resolve()==origin.resolve():
        raise RuntimeError('Refusing to create a fixture tag in the source repository')
    before=git(source,'for-each-ref','--format=%(refname) %(objectname)','refs/tags')
    # LOCAL disposable fixture annotation only. NEVER PUSH this tag, and never
    # create it in the source repository. It exercises the real availability
    # reader before requiring the separate missing-Prepare refusal.
    git(origin,'-c','user.name=Recovery Fixture','-c','user.email=fixture@example.invalid',
        'tag','-a',FIXTURE_AVAILABILITY_TAG,target,'-m','Disposable recovery qualification fixture; never publish')
    kind=git(origin,'cat-file','-t','refs/tags/'+FIXTURE_AVAILABILITY_TAG)
    observed=git(origin,'rev-parse','refs/tags/'+FIXTURE_AVAILABILITY_TAG+'^{commit}')
    after=git(source,'for-each-ref','--format=%(refname) %(objectname)','refs/tags')
    assert kind=='tag' and observed==target and before==after
    return dict(fixture_local_tag=FIXTURE_AVAILABILITY_TAG,annotated_tag_type=kind,
        tag_target=observed,source_tags_before=before,source_tags_after=after)


def protected_refusal_state(snapshot):
    value=dict(snapshot)
    if 'git_status_porcelain_ignored' in value:
        # Host admission may create only this control lease after bootstrap.
        # Keep the full raw status in artifacts; no application path is omitted.
        value['git_status_porcelain_ignored']='\n'.join(line for line in
            value['git_status_porcelain_ignored'].splitlines()
            if line!='!! .agent/updates/control.lock')
    return value


def verify_major_refusal(returncode, output, before, after):
    assert returncode != 0, 'Unprepared major update unexpectedly succeeded'
    assert 'Preparation needs action. Run agent prepare-8' in output, 'Not a named Prepare readiness refusal'
    assert protected_refusal_state(before) == protected_refusal_state(after), 'Refused major update changed source, application or containers'
    return True


def full_rebuild_command(agent, ref):
    return [str(agent), 'update', '--self-update=false', '--remote=origin',
            '--ref='+ref, '--checkout=true', '--rebuild=all', '--include-ui=true',
            '--local-changes=abort', '--skip-check']


def verified_sqlite_shm(path):
    if not path.name.endswith('-shm'):
        return False
    database = path.with_name(path.name[:-4])
    try:
        if not stat.S_ISREG(database.lstat().st_mode):
            return False
        with database.open('rb') as stream:
            if stream.read(16) != b'SQLite format 3\x00':
                return False
        # Immutable read-only validation cannot create sidecars or take WAL
        # reader slots. A merely named ordinary file is not an exemption.
        connection=sqlite3.connect(database.resolve().as_uri()+'?mode=ro&immutable=1',uri=True)
        try:
            connection.execute('PRAGMA schema_version').fetchone()
        finally:
            connection.close()
        return True
    except (FileNotFoundError,sqlite3.DatabaseError):
        return False


def application_snapshot(root):
    """Inventory identities without following symlinks; only proven SQLite SHM bytes vary."""
    result = {}
    def visit(path):
        relative=str(path.relative_to(root))
        try:
            info=path.lstat()
        except FileNotFoundError:
            result[relative]={'absent':True}
            return
        entry=dict(uid=info.st_uid,gid=info.st_gid,mode=info.st_mode,
                   device=info.st_dev,inode=info.st_ino)
        result[relative]=entry
        if stat.S_ISLNK(info.st_mode):
            entry['link_sha256']=hashlib.sha256(os.fsencode(os.readlink(path))).hexdigest()
        elif stat.S_ISREG(info.st_mode):
            if verified_sqlite_shm(path):
                # Read-only SQLite clients change reader slots. Retain sidecar
                # identity/permissions, while always hashing the database/WAL.
                entry['volatile_sqlite_shared_memory']=True
            else:
                entry['sha256']=hashlib.sha256(path.read_bytes()).hexdigest()
        elif stat.S_ISDIR(info.st_mode):
            for child in sorted(path.iterdir()):
                visit(child)
    for name in ('config','data','.env'):
        visit(root/name)
    return result


def refusal_snapshot(root, git, index_identity, run, project):
    return dict(head=git(root,'rev-parse','HEAD'),index=index_identity(),
        application=application_snapshot(root),admin_state=admin_state_metadata(run),
        git_status_porcelain_ignored=git(root,'status','--porcelain=v1','--ignored','--untracked-files=all'),
        docker_image_tag_bindings=sorted(run('docker','image','ls','--no-trunc','--digests',
            '--format','{{.ID}} {{.Repository}}:{{.Tag}} {{.Digest}}').splitlines()),
        project_containers=sorted(run('docker','ps','-aq','--no-trunc',
            '--filter','label=com.docker.compose.project='+project).splitlines()),
        container=run('docker','inspect','--format',
            '{{.Id}} {{.Image}} {{.State.Running}}','admin_ui'))


def run_unprepared_admission(run, wrapper, agent, install, snapshot, log=None):
    # Install the exact target CLI and prepare only its normal control artifacts
    # before measuring the actual admission. The stale command is never invoked.
    run(*wrapper,'--plan-only',timeout=2400)
    assert agent.read_bytes()[:4]==b'\x7fELF', 'Refusal must exercise the actual target CLI'
    before=snapshot()
    result=subprocess.run(full_rebuild_command(agent,TARGET_REF),cwd=install,
        capture_output=True,text=True,timeout=2400)
    after=snapshot()
    if log is not None:
        with log.open('a') as stream:
            stream.write(result.stdout);stream.write(result.stderr)
            stream.write('\nNegative admission pre/post evidence:\n'+json.dumps(dict(before=before,after=after))+'\n')
    verify_major_refusal(result.returncode,result.stdout+result.stderr,before,after)
    return result,before,after


def observer_image_identity(run, image):
    # Require the already-built real candidate image; never pull or relabel it.
    identity=run('docker','image','inspect',image,'--format','{{.Id}}')
    if (not identity.startswith('sha256:') or len(identity)!=71
            or any(char not in '0123456789abcdef' for char in identity[7:])):
        raise RuntimeError('The prebuilt synthetic Engine observer image is unavailable')
    return identity


def recovery_compose_services(install, image, driver, state_volume, engine_image=None):
    services={'admin_ui':{
        'image':image,'container_name':'admin_ui','network_mode':'host',
        'build':{'context':'.','dockerfile':'admin_ui/Dockerfile','network':'host',
            'args':{'AAVA_BUILD_COMMIT':'${AAVA_BUILD_COMMIT:-}','AAVA_BUILD_VERSION':'${AAVA_BUILD_VERSION:-}'}},
        'env_file':['.env'],'environment':{'PROJECT_ROOT':'/app/project','HOST_PROJECT_ROOT':str(install)},
        'volumes':[str(install)+':/app/project',str(install)+'/data:/app/data',
            '/var/run/docker.sock:/var/run/docker.sock',state_volume+':/var/lib/ava-admin']}}
    if engine_image is not None:
        # Same observer as packaged preparation qualification: actual Engine
        # sessions handler and empty SessionStore, no voice/provider/ARI startup.
        services['ai_engine']={'image':engine_image,'network_mode':'host','env_file':['.env'],
            'command':['python','/rig.py','engine'],
            'volumes':[str(install)+'/config:/app/config:ro',str(driver)+':/rig.py:ro']}
    return services


def build_baseline_admin(run, install, image, commit='', release=''):
    run('docker','build','-t',image,'-f',str(install/'admin_ui/Dockerfile'),
        '--build-arg','AAVA_BUILD_COMMIT='+commit,'--build-arg','AAVA_BUILD_VERSION='+release,str(install),timeout=1800)


def build_target_identity(run, install, target, output):
    # The checked-out target owns its source version; never label it as the baseline.
    run('python3', str(install/'scripts/build_prepare8_identity.py'), '--root', str(install),
        '--source-commit', target, '--output', str(output))
    return json.loads(output.read_text())


def bounded_docker_evidence(*args, limit=16384, seconds=5):
    process = subprocess.Popen(['docker',*args],stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
    output=bytearray();deadline=time.monotonic()+seconds
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout,selectors.EVENT_READ)
            while len(output)<limit:
                remaining=deadline-time.monotonic()
                if remaining<=0 or not selector.select(remaining):break
                chunk=os.read(process.stdout.fileno(),min(4096,limit-len(output)))
                if not chunk:break
                output.extend(chunk)
    finally:
        if process.poll() is None:process.kill()
        process.wait(timeout=5)
        process.stdout.close()
    return output.decode('utf-8',errors='replace')


def admin_failure_diagnostics(project, created=False, read=bounded_docker_evidence):
    not_collected={'ownership':'unconfirmed; startup diagnostics not collected'}
    if not created:
        return not_collected
    try:
        observed=read('inspect','--format','{{.Id}} {{index .Config.Labels "com.docker.compose.project"}}','admin_ui',limit=512).split()
        if len(observed)!=2 or observed[1]!=project or len(observed[0])!=64 or any(c not in '0123456789abcdef' for c in observed[0]):
            return not_collected
        container_id=observed[0]
        return {'ownership':'fixture_project','container_id':container_id,
            'state':read('inspect','--format','{{json .State}}',container_id,limit=4096),
            'logs':read('logs','--tail','80',container_id)}
    except Exception:
        return not_collected


def admin_state_metadata(run):
    code="import json,os,stat; p='/var/lib/ava-admin'; s=os.stat(p); print(json.dumps(dict(uid=s.st_uid,gid=s.st_gid,mode=oct(stat.S_IMODE(s.st_mode)),empty=not os.listdir(p))))"
    return json.loads(run('docker','exec','admin_ui','python3','-c',code))


def create_admin_state_volume(run, name, owner):
    """Never adopt a pre-existing volume, even with a colliding fixture name."""
    if subprocess.run(['docker','volume','inspect',name], capture_output=True, timeout=10).returncode == 0:
        raise RuntimeError('Refusing an existing Admin fixture state volume')
    run('docker','volume','create','--label','io.ava.fixture='+owner,name)
    return name


def remove_admin_state_volume(run, name, owner):
    """Remove only the volume created by this fixture, and require success."""
    observed = run('docker','volume','inspect',name,'--format','{{ index .Labels "io.ava.fixture" }}')
    if observed != owner:
        raise RuntimeError('Admin fixture state volume ownership changed; refusing removal')
    run('docker','volume','rm',name)


def checkout_contents_clean(root):
    """Content-only Git readers: diff --quiet can refresh the index despite optional-locks=0."""
    environment={key:value for key,value in os.environ.items() if not key.startswith('GIT_')}
    environment['GIT_OPTIONAL_LOCKS']='0'
    common=['git','-c','core.fsmonitor=false','-C',str(root)]
    staged=subprocess.run([*common,'diff-index','--cached','--no-ext-diff','--no-textconv','--quiet','HEAD','--'],
                          capture_output=True,env=environment,timeout=30)
    worktree=subprocess.run([*common,'diff-files','-p','--no-ext-diff','--no-textconv','--'],
                            capture_output=True,env=environment,timeout=30)
    return staged.returncode==0 and worktree.returncode==0 and not worktree.stdout


def qualify_case(args, negative=False):
    if os.geteuid()!=0 or not os.sys.platform.startswith('linux'):
        raise RuntimeError('Requires a disposable native Linux Docker runner as root')
    source=Path(args.source_repo).resolve()
    output=Path(args.output).resolve();output.parent.mkdir(parents=True,exist_ok=True)
    log=output.with_suffix('.log')
    facts={'schema_version':1,'passed':False,'phase':'setup',
           'scope':('7.7.7 without Prepare refusal; synthetic Engine observer, no ARI/calls/providers' if negative else '8-to-8 bootstrap, full rebuild and Admin identity; no engine, calls or providers')}
    area=Path(tempfile.mkdtemp(prefix='ava-recover-identity-',dir='/tmp'))
    install=area/'installation';origin=area/'origin.git';script=area/'target-recovery.sh'
    project='identity-'+area.name.rsplit('-',1)[-1]
    state_volume=project+'-admin-state'
    state_created=False
    fixture_container_created=False
    image='ava-admin-identity:'+project
    compose=install/'docker-compose.identity-rig.yml'
    compose_args=['docker','compose','--project-directory',str(install),'-p',project,'-f',str(compose)]
    def run(*command,timeout=180,cwd=None):
        result=subprocess.run(command,capture_output=True,text=True,timeout=timeout,cwd=cwd)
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
        git(origin,'update-ref','refs/heads/'+TARGET_REF,target)
        # Fetch only fixed public objects when the private shallow mirror lacks them.
        old=select_baseline(git,origin) if negative else select_eight_baseline(git,origin,target)
        facts['baseline_ref']=BASELINE_REF if negative else EIGHT_BASELINE_COMMIT
        facts['major_upgrade_acceptance']=False
        facts['incoming_main_commit']=INCOMING_MAIN_COMMIT
        facts['source_commit']=old
        if negative:
            facts['availability_tag_proof']=create_fixture_availability_tag(git,source,origin,target)
        run('git','clone','--no-local',str(origin),str(install))
        git(install,'checkout','-B','fixture-source',old)
        if negative:
            assert git(install,'cat-file','-t','refs/tags/'+FIXTURE_AVAILABILITY_TAG)=='tag'
            assert git(install,'rev-parse',FIXTURE_AVAILABILITY_TAG+'^{commit}')==target
            facts['availability_tag_proof']['install_tag_verified']=True
        # The fetched target copy is used externally; the old on-disk copy is
        # deliberately retained until the normal updater checks out its target.
        target_script_source=target_recovery_script_bytes(origin,target)
        script.write_bytes(target_script_source)
        facts.update(verify_external_target_script(script,install,target_script_source))
        with (install/'.git/info/exclude').open('a') as exclusions:
            exclusions.write('\n/docker-compose.identity-rig.yml\n')
        install.chmod(0o2775);os.chown(install,0,1000)
        with socket.socket() as sock, socket.socket() as health_sock:
            sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
            health_sock.bind(('127.0.0.1',0));health_port=health_sock.getsockname()[1]
        (install/'.env').write_text('JWT_SECRET=synthetic-recovery-identity-fixture-secret\n'
            +'UVICORN_HOST=127.0.0.1\nUVICORN_PORT='+str(port)+'\n'
            +'HEALTH_BIND_HOST=127.0.0.1\nHEALTH_BIND_PORT='+str(health_port)+'\n'
            +'HOST_PROJECT_ROOT='+str(install)+'\nCOMPOSE_PROJECT_NAME='+project+'\n'
            +'COMPOSE_FILE='+compose.name+'\n')
        seed=source/'admin_ui/backend/tests/rigs/prepare8_packaged.py'
        services=recovery_compose_services(install,image,seed,state_volume,
            args.engine_image if negative else None)
        if negative:
            facts['synthetic_engine_observer']={
                'synthetic':True,'role':'packaged Engine sessions handler with empty SessionStore',
                'image':args.engine_image,'image_id':observer_image_identity(run,args.engine_image),
                'docker_version':run('docker','version','--format','{{.Server.Version}}'),
                'compose_version':run('docker','compose','version','--short'),
                'no_ari_or_provider_startup':True}
        compose.write_text(json.dumps({'services':services,
            'volumes':{state_volume:{'external':True,'name':state_volume}}}))
        facts['phase']='baseline_build'
        build_baseline_admin(run,install,image, '' if negative else old,
                             '' if negative else '8.0.0')
        baseline_expected = {} if negative else build_target_identity(
            run, install, old, area/'baseline-expected.json')
        assert identity(image)==baseline_expected, 'Baseline image/source descriptor mismatch'
        facts['baseline_descriptor']=baseline_expected
        create_admin_state_volume(run,state_volume,project)
        state_created=True
        facts['phase']='fixture_seed'
        # Fixture creation may write the root-owned old tracked YAML. Run only
        # this setup as root; the serving Admin keeps its normal entrypoint.
        run('docker','run','--rm','--pull=never','--user','0:0','--entrypoint','python',
            '-e','PROJECT_ROOT=/app/project','-v',str(install)+':/app/project',
            '-v',str(seed)+':/rig.py:ro','-v',state_volume+':/var/lib/ava-admin',image,'/rig.py','seed','/app/project')
        # Seed only runtime stores/accounts. Preserve the real old tracked YAML.
        git(install,'checkout','--','config/ai-agent.yaml')
        users=install/'config/users.json'
        os.chown(users,1000,1000);users.chmod(0o600)
        # Golden 7.7.7 defaults to Local AI. This hosted-only fixture selects a
        # real existing provider through normal ignored operator configuration;
        # it must not authorize or start the absent Local AI service.
        local=install/'config/ai-agent.local.yaml'
        local.write_text('default_provider: deepgram\nactive_pipeline: null\n')
        os.chown(local,1000,1000);local.chmod(0o600)
        database=install/'data/operator/agents.db'
        with sqlite3.connect(database) as connection:
            connection.execute('UPDATE agents SET provider=?',('deepgram',))
        facts['fixture_profile']='hosted deepgram; Admin only; no provider connections'
        # Root creates fixture stores, then hands only runtime data to the
        # normal UID1000 writer. Tracked source/Git ownership remains root.
        os.chown(install/'data',1000,1000);(install/'data').chmod(0o2775)
        for directory,_,files in os.walk(install/'data/operator'):
            os.chown(directory,1000,1000);Path(directory).chmod(0o2775)
            for name in files:os.chown(Path(directory)/name,1000,1000)
        assert checkout_contents_clean(install),'Tracked fixture content differs from HEAD'
        tracked=subprocess.check_output(['git','-C',str(install),'ls-files','-z']).split(b'\0')
        offenders=[os.fsdecode(path) for path in tracked if path and (install/os.fsdecode(path)).lstat().st_uid!=0]
        assert not offenders,'Tracked ownership changed: '+repr(offenders)
        index=install/'.git/index'
        def index_identity():
            info=index.stat()
            return dict(sha256=hashlib.sha256(index.read_bytes()).hexdigest(),inode=info.st_ino,
                uid=info.st_uid,gid=info.st_gid,mode=oct(info.st_mode))
        original_index=index_identity()
        assert original_index['uid']==0
        facts['index_before_startup']=original_index
        facts['phase']='baseline_start'
        run(*compose_args,'up','-d','--no-build','--pull','never',*services)
        fixture_container_created=True
        for attempt in range(120):
            try:
                with urlopen('http://127.0.0.1:'+str(port)+'/health',timeout=2) as response:
                    if response.status==200:break
            except (URLError,TimeoutError):pass
            time.sleep(.5)
        else:raise RuntimeError('Baseline Admin did not start')
        if negative:
            for attempt in range(120):
                try:
                    with urlopen('http://127.0.0.1:'+str(health_port)+'/sessions/stats',timeout=2) as response:
                        stats=json.load(response)
                    assert stats['active_calls']==0 and stats['sessions']==[]
                    assert stats['active_playbacks']==0 and stats['provider_sessions']==0
                    facts['synthetic_engine_observer']['sessions_stats']=stats
                    break
                except (URLError,TimeoutError):time.sleep(.5)
            else:raise RuntimeError('Synthetic Engine observer did not become ready')
        facts['index_after_startup']=index_identity()
        assert facts['index_after_startup']==original_index,('Admin startup changed index fields',
            {key:[original_index[key],facts['index_after_startup'][key]] for key in original_index if original_index[key]!=facts['index_after_startup'][key]})
        assert identity('admin_ui',running=True)==baseline_expected
        facts['baseline_admin_state']=admin_state_metadata(run)
        if negative:
            assert facts['baseline_admin_state']['empty'], 'Released baseline must not populate future Admin state'
        else:
            assert facts['baseline_admin_state']['uid']==1000 and facts['baseline_admin_state']['mode']=='0o700'
        url='http://127.0.0.1:'+str(port)
        def api(path, *, method='GET', token=None, payload=None, form=None):
            headers={}
            if token:headers['Authorization']='Bearer '+token
            data=None
            if form is not None:
                data=urlencode(form).encode();headers['Content-Type']='application/x-www-form-urlencoded'
            elif payload is not None:
                data=json.dumps(payload).encode();headers['Content-Type']='application/json'
            try:
                with urlopen(Request(url+path,data=data,headers=headers,method=method),timeout=90) as response:
                    return response.status,json.load(response)
            except HTTPError as error:
                return error.code,json.load(error)
        status,login=api('/api/auth/login',method='POST',form={'username':'fixture','password':'fixture-password'})
        assert status==200,('Fixture login failed',status)
        selection={'schema_version':1,'mode':'advanced','ref':TARGET_REF}
        for path in (install/'.agent',install/'.agent/updates',install/'.agent/updates/jobs',install/'.agent/update-backups'):
            path.mkdir(exist_ok=True);os.chown(path,0,1000);path.chmod(0o750)
        private=install/'.agent/update-backups/fixture-private-backup-sentinel.txt'
        private.write_text('Synthetic private backup sentinel');private.chmod(0o600)
        def private_identity():
            info=private.stat()
            return (info.st_ino,info.st_uid,info.st_gid,info.st_mode,info.st_mtime_ns,info.st_ctime_ns,private.read_bytes())
        private_before=private_identity()
        status,_=api('/api/upgrade-prep/8/selection',method='PUT',token=login['access_token'],payload=selection)
        assert status==409,('Legacy root-only state must refuse the actual Admin write',status)
        facts['legacy_selection_write_status']=status
        # Fixture-only bounded identity evidence: no environment or credentials.
        row=json.loads(run('docker','inspect','--type','container','admin_ui'))[0]
        facts['writer_binding']={
            'id':row['Id'],'state':{key:row['State'].get(key) for key in
                ('Running','Paused','Restarting','Dead','Pid','StartedAt')},
            'service':row['Config']['Labels'].get('com.docker.compose.service'),
            'working_dir':row['Config']['Labels'].get('com.docker.compose.project.working_dir'),
            'mounts':[{key:mount.get(key) for key in ('Type','Source','Destination','RW')}
                for mount in row['Mounts']],
            'checkout_gid':install.stat().st_gid}
        probe="""import json
rows=dict(line.split(':',1) for line in open('/proc/1/status').read(16385).splitlines() if ':' in line)
print(json.dumps({'identity':{name:rows.get(name) for name in ('Uid','Gid','Groups')},
    'uid_map':open('/proc/1/uid_map').read(4097),'gid_map':open('/proc/1/gid_map').read(4097)}))
"""
        observation=subprocess.run(['docker','exec','--user','0:0',row['Id'],'python3','-c',probe],
            capture_output=True,text=True,timeout=10)
        facts['writer_process']={'returncode':observation.returncode,
            'stdout':observation.stdout[:8192],'stderr':observation.stderr[:2048]}
        assert not (install/'data/upgrade-prep').exists()
        facts['index_before_content_check']=index_identity()
        assert checkout_contents_clean(install),'Tracked fixture content differs from HEAD'
        facts['index_after_content_check']=index_identity()
        assert facts['index_before_content_check']==facts['index_after_content_check']==original_index,(
            'Pre-bootstrap index changed',facts['index_before_content_check'],facts['index_after_content_check'])
        facts.update(fixture_tracked_checkout_clean=True,fixture_index_unchanged=True,fixture_index_owner_uid=0,
            fixture_users_uid=users.stat().st_uid,fixture_agents_uid=(install/'data/operator/agents.db').stat().st_uid)
        agent=area/'bin/agent';agent.parent.mkdir()
        # The old installed command is not relied on or invoked by this route.
        agent.write_text('#!/bin/sh\necho stale-agent-must-not-run >&2\nexit 99\n');agent.chmod(0o755)
        facts['phase']='target_script_bootstrap_and_update'
        verify_external_target_script(script,install,target_script_source)
        wrapper=['bash',str(script),'--repo',str(install),'--ref',TARGET_REF,
                 '--agent-bin',str(agent),'--include-ui','--local-changes','abort',
                 '--no-repair','--yes','--skip-check']
        if negative:
            def snapshot():
                return refusal_snapshot(install,git,index_identity,run,project)
            result,before,after=run_unprepared_admission(run,wrapper,agent,install,snapshot,log)
            assert checkout_contents_clean(install), 'Refused update changed tracked source contents'
            assert agent.read_bytes()[:4]==b'\x7fELF', 'Refusal must exercise the actual target CLI'
            assert identity('admin_ui',running=True)=={}, 'Refusal replaced the legacy descriptor'
            assert private_identity()==private_before
            assert not (install/'data/upgrade-prep').exists()
            facts.update(passed=True,phase='major_update_refused',
                refusal_returncode=result.returncode,
                admission_scope='after exact target CLI bootstrap and normal control-directory preparation',
                refusal_reason='Preparation needs action. Run agent prepare-8',
                inventory_control_exception='Only ignored .agent/updates/control.lock presence; full raw status retained',
                source_application_containers_unchanged=True,
                refusal_before=before,refusal_after=after,legacy_descriptor_unavailable=True)
            return
        # Bootstrap using the exact external helper, then use the actual CLI's
        # supported full rebuild flag. The wrapper does not expose --rebuild.
        run(*wrapper,'--plan-only',timeout=2400)
        run(*full_rebuild_command(agent,TARGET_REF),timeout=2400,cwd=install)
        # Reobserve the recreated writer through the helper's normal handoff.
        run(*wrapper,'--plan-only',timeout=2400)
        facts['full_rebuild_requested']=True
        assert agent.read_bytes()[:4]==b'\x7fELF','Target CLI was not actually bootstrapped'
        assert git(install,'rev-parse','HEAD')==target
        expected_path=area/'expected.json'
        expected=build_target_identity(run, install, target, expected_path)
        actual=identity('admin_ui',running=True)
        assert actual and actual==expected,'Running Admin lacks the exact qualified target descriptor'
        tool_files={
            'scripts/ava-upgrade-backup.sh','scripts/ava-restore-7x.sh',
            *('scripts/upgrade_recovery/'+name+'.py' for name in
                ('backup','restore','common','images','volumes','host_command','backup_receipt'))}
        assert set(actual['modules_sha256'])==tool_files,'Unexpected recovery tool closure'
        facts.update(phase='qualified_descriptor',descriptor=actual,qualified_descriptor=True,
            python_modules=7,shell_entrypoints=2)
        facts['phase']='target_admin_handoff'
        for attempt in range(120):
            try:
                status,login=api('/api/auth/login',method='POST',form={'username':'fixture','password':'fixture-password'})
                if status==200:break
                raise AssertionError(('Target fixture login failed',status))
            except (URLError,TimeoutError):time.sleep(.5)
        else:raise RuntimeError('Target Admin did not become ready')
        facts['target_writer_container_id']=run('docker','inspect','admin_ui','--format','{{.Id}}')
        assert facts['target_writer_container_id']!=row['Id'], 'Full rebuild did not recreate the actual Admin writer'
        facts['target_admin_state']=admin_state_metadata(run)
        assert facts['target_admin_state']['uid']==1000 and facts['target_admin_state']['mode']=='0o700', 'Target image must retain its private Admin state metadata'
        facts['handoff_state_permissions']={}
        for relative in ('.agent','.agent/updates','.agent/updates/jobs',
                         '.agent/updates/control.lock','.agent/updates/update.lock'):
            path=install/relative
            try:
                info=path.lstat()
                facts['handoff_state_permissions'][relative]={
                    'uid':info.st_uid,'gid':info.st_gid,'mode':oct(info.st_mode),'inode':info.st_ino}
            except FileNotFoundError:
                facts['handoff_state_permissions'][relative]={'absent':True}
        status,stored=api('/api/upgrade-prep/8/selection',method='PUT',token=login['access_token'],payload=selection)
        assert status==200 and stored==selection,('Normal Admin handoff write failed',status,stored)
        status,_=api('/api/upgrade-prep/8',token=login['access_token'])
        assert status==200,('Normal Admin preparation read failed',status)
        read=json.loads(run('docker','exec','--user','1000:1000','admin_ui','python','-c',
            'import json;from services.upgrade_prep_gate import load_selection;print(json.dumps(load_selection("/app/project")))'))
        assert read==selection,'Actual UID1000 reader could not load its persisted selection'
        for relative in ('.agent/updates','.agent/updates/jobs'):
            assert ((install/relative).stat().st_mode & 0o7777)==0o3770
        lock=install/'.agent/updates/update.lock'
        # A completed CLI run removes its lock. Seed a root-owned stand-in so the
        # sticky-directory check below still probes a root CLI lock.
        assert not lock.exists(),'Completed CLI update left update.lock behind'
        lock.write_text('pid=0 started_at=fixture\n');lock.chmod(0o644)
        def lock_identity():
            info=lock.lstat()
            return (info.st_ino,info.st_uid,info.st_gid,info.st_mode,info.st_mtime_ns,info.st_ctime_ns)
        lock_before=lock_identity()
        assert lock_before[1]==0,'Fixture must exercise a root-owned CLI lock'
        sticky_probe="""import os
from pathlib import Path
root=Path('/app/project/.agent/updates')
own=root/'fixture-other-writer'
own.write_text('synthetic sticky-directory check')
own.unlink()
try:
    (root/'update.lock').unlink()
except PermissionError:
    pass
else:
    raise AssertionError('cross-writer unlink unexpectedly allowed')
"""
        run('docker','exec','--user','1001:1000','admin_ui','python','-c',sticky_probe)
        assert lock_identity()==lock_before,'Sticky test changed root CLI lock metadata'
        # Root runner facts must remain replaceable by the verified control
        # plane directory owner, using the real cancellation write primitive.
        jobs=install/'.agent/updates/jobs'
        assert jobs.stat().st_uid==1000,'Shared jobs directory must belong to the verified Admin writer'
        assert (install/'.agent/updates').stat().st_uid==0
        sample=jobs/'fixture-stopped-runner-metadata.json'
        sample.write_text(json.dumps({'status':'running','fixture':True}))
        os.chown(sample,0,1000);sample.chmod(0o644)
        root_sample=jobs/'fixture-root-runner-metadata.json'
        root_sample.write_text('{}');os.chown(root_sample,0,1000);root_sample.chmod(0o644)
        replace_probe="""from pathlib import Path
from services.update_job_control import _atomic_write
path=Path('/app/project/.agent/updates/jobs/fixture-stopped-runner-metadata.json')
_atomic_write(path, {'status':'cancelled','fixture':True})
"""
        run('docker','exec','--user','1000:1000','admin_ui','python','-c',replace_probe)
        assert json.loads(sample.read_text())=={'status':'cancelled','fixture':True}
        assert sample.stat().st_uid==1000 and (sample.stat().st_mode & 0o777)==0o644
        jobs_probe="""from pathlib import Path
root=Path('/app/project/.agent/updates/jobs')
own=root/'fixture-other-writer'
own.write_text('synthetic own-writer control')
own.unlink()
for name in ('fixture-stopped-runner-metadata.json','fixture-root-runner-metadata.json'):
    try:
        (root/name).unlink()
    except PermissionError:
        pass
    else:
        raise AssertionError('cross-writer job unlink unexpectedly allowed')
"""
        run('docker','exec','--user','1001:1000','admin_ui','python','-c',jobs_probe)
        assert sample.exists() and root_sample.exists()
        sample.unlink();root_sample.unlink()
        facts.update(shared_directory_mode='03770',cli_lock_removed_after_completion=True,
            cross_writer_lock_unlink_refused=True,
            root_lock_metadata_unchanged=True,verified_admin_jobs_owner_uid=1000,
            root_runner_metadata_replaced_by_real_admin_atomic_write=True,
            cross_writer_job_unlink_refused=True)

        assert private_identity()==private_before,'Recovery changed a private backup file'
        assert not (install/'data/upgrade-prep').exists(),'Selection must not create preparation records'
        facts.update(selection_write_status=200,selection_read_status=200,selection_reader_uid=1000,
            private_backup_unchanged=True,no_preparation_record_created=True)
        # The ordinary non-root owner path must retain its private owner-writer
        # permissions, independently of the newly shared root-checkout layout.
        facts['phase']='nonroot_owner_handoff'
        nonroot=Path(tempfile.mkdtemp(prefix='ava-nonroot-state-',dir='/tmp'))
        try:
            os.chown(nonroot,1000,1000);nonroot.chmod(0o750)
            library=script.read_text().replace('\nmain "$@"\n','\n')
            assert library!=script.read_text()
            body='\nREPO='+str(nonroot)+'\nTARGET_UID=1000\nTARGET_GID=1000\nprepare_updater_state_dirs\nprintf fixture > "$REPO/.agent/updates/owner-writer"\n'
            def owner_user():
                os.setgroups([1000]);os.setgid(1000);os.setuid(1000)
            child=subprocess.run(['bash','-s'],input=library+body,cwd=nonroot,
                env={'PATH':os.defpath,'HOME':str(nonroot)},preexec_fn=owner_user,
                capture_output=True,text=True,timeout=15)
            assert child.returncode==0,child.stderr[-4096:]
            assert (nonroot/'.agent/updates/owner-writer').stat().st_uid==1000
            assert ((nonroot/'.agent/updates').stat().st_mode & 0o7777)==0o750
            facts['nonroot_checkout_owner_writer_uid']=1000
        finally:shutil.rmtree(nonroot)

        facts.update(passed=True,phase='complete',descriptor=actual,
            admin_image=run('docker','inspect','admin_ui','--format','{{.Image}}'),
            actual_cli_sha256=hashlib.sha256(agent.read_bytes()).hexdigest(),
            fixture_skip_check=True)
        print(json.dumps({'passed':True,'qualified_descriptor':True,'python_modules':7,'shell_entrypoints':2,'target_commit':target}))
    except BaseException as error:
        facts['error']=str(error)[-4096:]
        facts['admin_failure_diagnostics']=admin_failure_diagnostics(project,fixture_container_created)
        with log.open('a') as stream:
            stream.write('\nAdmin failure diagnostics before teardown:\n'+json.dumps(facts['admin_failure_diagnostics'])+'\n')
        raise
    finally:
        # Only this fixture project, image tag and temporary files are removed.
        if compose.exists():subprocess.run([*compose_args,'down','--remove-orphans'],capture_output=True,timeout=120)
        subprocess.run(['docker','image','rm',image],capture_output=True,timeout=120)
        try:
            if state_created:
                remove_admin_state_volume(run,state_volume,project)
                facts['admin_state_volume_removed']=True
        except Exception as cleanup_error:
            facts['passed']=False
            facts['cleanup_error']=str(cleanup_error)[-4096:]
            raise
        finally:
            output.write_text(json.dumps(facts,indent=2)+'\n')
            shutil.rmtree(area)


def qualify(args):
    qualify_case(args, negative=True)
    output=Path(args.output).resolve()
    negative=json.loads(output.read_text())
    try:
        qualify_case(args)
    finally:
        positive=json.loads(output.read_text())
        positive['unprepared_777_refusal']=negative
        output.write_text(json.dumps(positive,indent=2)+'\n')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-repo',default=str(Path(__file__).resolve().parents[2]))
    parser.add_argument('--output',required=True)
    parser.add_argument('--engine-image',default='ai-engine:test',
        help='Already-built candidate image for the negative synthetic sessions observer only')
    qualify(parser.parse_args())
