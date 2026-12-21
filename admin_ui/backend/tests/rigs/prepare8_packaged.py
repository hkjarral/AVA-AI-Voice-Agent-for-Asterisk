"""Disposable native-Linux qualification of the packaged Prepare observations.

Runs the normal Admin entrypoint and real authenticated HTTP route. The engine
role serves Engine's actual sessions handler over a real empty SessionStore;
no ARI connection, provider request or call is made. Never targets an install.
"""
import argparse
import ast
import hashlib
import json
import os
import re
import selectors
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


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


def engine():
    # Executing /rig.py sets sys.path[0] to /, not the image WORKDIR.
    sys.path.insert(0, "/app")
    import asyncio
    from aiohttp import web
    from src.engine import Engine
    from src.core.session_store import SessionStore
    async def serve():
        instance = Engine.__new__(Engine)
        instance.session_store = SessionStore()
        instance._pre_stasis_channels = set()
        app = web.Application()
        app.router.add_get('/sessions/stats', instance._sessions_stats_handler)
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, '127.0.0.1', int(os.environ['HEALTH_BIND_PORT'])).start()
        await asyncio.Event().wait()
    asyncio.run(serve())


def seed(root):
    sys.path.insert(0, "/app")
    from passlib.hash import pbkdf2_sha256
    from agents_store import SCHEMA
    config = root/'config';config.mkdir(exist_ok=True)
    (config/'ai-agent.yaml').write_text('providers:\n  fixture:\n    type: local\n')
    (config/'users.json').write_text(json.dumps({'fixture':dict(username='fixture',
        hashed_password=pbkdf2_sha256.hash('fixture-password'), disabled=False, must_change_password=False)}))
    (config/'users.json').chmod(0o600)
    database = root/'data/operator/agents.db'
    database.parent.mkdir(parents=True,exist_ok=True)
    connection = sqlite3.connect(database)
    connection.executescript(SCHEMA)
    connection.execute('INSERT INTO agents(id,slug,display_name,provider,prompt,is_active,is_default,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)',
        ('fixture','fixture','Fixture','fixture','Synthetic fixture',1,1,'fixture','fixture'))
    connection.execute("INSERT INTO schema_migrations(version,applied_at) VALUES(1,'fixture')")
    connection.commit();connection.close()


def command(*args, **kwargs):
    result = subprocess.run(args,capture_output=True,text=True,timeout=120,**kwargs)
    if result.returncode:
        # This driver targets only its synthetic disposable fixture. Keep the
        # bounded startup error so a failure before collection is diagnosable.
        raise RuntimeError('fixture subprocess exit '+str(result.returncode)+': '+result.stderr[-4096:])
    return result.stdout.strip()


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0))
        return sock.getsockname()[1]


def request(url, *, token=None, body=None, form=False, timeout=90):
    headers = {}
    if token:headers['Authorization']='Bearer '+token
    data = body.encode() if form else None if body is None else json.dumps(body).encode()
    if data is not None:headers['Content-Type']='application/x-www-form-urlencoded' if form else 'application/json'
    with urlopen(Request(url,data=data,headers=headers),timeout=timeout) as response:
        return json.load(response)


def bounded_docker_evidence(*args, limit=16384, seconds=5):
    """Bound both read volume and duration, including a stuck Docker client."""
    process = subprocess.Popen(['docker', *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    output = bytearray()
    deadline = time.monotonic()+seconds
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while len(output)<limit:
                remaining = deadline-time.monotonic()
                if remaining<=0 or not selector.select(remaining):break
                chunk = os.read(process.stdout.fileno(), min(4096,limit-len(output)))
                if not chunk:break
                output.extend(chunk)
    finally:
        if process.poll() is None:process.kill()
        process.wait(timeout=2)
        process.stdout.close()
    # Only disposable synthetic containers are queried. Still omit credential
    # lines so a broken seed cannot expose a generated first-run password.
    return '\n'.join(line for line in output.decode('utf-8',errors='replace').splitlines()
                     if not any(word in line.lower() for word in ('password','jwt_secret','access_token','bearer ')))


def diagnose_server_refusal():
    """Recheck only in this disposable fixture. Never log probe payloads or credentials."""
    script = """
import os, re, runpy, subprocess, traceback
path = '/usr/local/lib/aava-update-preflight.py'
probe = runpy.run_path(path)
run = subprocess.run
def observe(args, **kwargs):
    result = run(args, **kwargs)
    if result.returncode:
        stderr = str(result.stderr).lower()
        flags = ('permission denied', 'operation not permitted', 'no such file',
                 'not found', 'invalid mount', 'read-only file system', 'timeout',
                 'cannot connect', 'unknown flag', 'address already in use',
                 'not a directory', 'out of memory', 'version is too old')
        flags += ('mounting', 'runc', 'chdir', 'starting container process', 'network namespace',
                  'statfs', 'procfd', 'no such process', 'executable file', 'rootfs', 'create shim',
                  '/proc/', '/external/', 'cgroup', 'mountpoint', 'openat2', 'failed to create task',
                  '/net/unix', 'boot_id', 'mountinfo', 'containerd', 'dockerd', '/usr/bin/')
        binds = [arg for arg in args if arg.startswith('type=bind,src=')]
        for index, bind in enumerate(binds):
            src, dst = [part.split('=', 1)[1] for part in bind.split(',')[1:3]]
            if src in stderr or dst in stderr:
                print('mount index', [index])
        print('docker exit', result.returncode, [i for i, k in enumerate(flags) if k in stderr])
        print('helper lines', [int(i) for i in re.findall(r'line ([0-9]{1,6})', stderr[:4096])[:8]])
    return result
subprocess.run = observe
try:
    probe['run'](os.environ['HOST_PROJECT_ROOT'], ['installed'])
except Exception as error:
    while error is not None:
        print('probe lines', [frame.lineno for frame in traceback.extract_tb(error.__traceback__)
                              if frame.filename == path][-10:])
        error = error.__cause__ or error.__context__
else:
    print('independent capacity recheck passed')
"""
    # Never substitute a successful diagnostic for the original observation.
    evidence = bounded_docker_evidence('exec', '--user', 'appuser', '-e', 'AAVA_PREFLIGHT_WEB=1',
                                   'admin_ui', 'python', '-c', script, limit=2048, seconds=65)
    return [line for line in evidence.splitlines()
            if line == 'independent capacity recheck passed'
            or re.fullmatch(r'(?:docker exit -?[0-9]+|helper lines|probe lines|mount index) \[[0-9, ]*\]', line)]


def qualify(args):
    info = json.loads(command('docker','info','--format','{{json .}}'))
    if info.get('OSType')!='linux' or any(name in info.get('OperatingSystem','').lower() for name in ('desktop','orbstack')):
        raise RuntimeError('Native Linux Docker is required; virtual desktop results do not qualify')
    if subprocess.run(['docker','inspect','admin_ui'],capture_output=True).returncode==0:
        raise RuntimeError('Refusing a Docker host with an existing admin_ui container')
    workspace = Path(tempfile.mkdtemp(prefix='ava-prepare8-rig-',dir='/tmp'))
    project = 'prepare8-'+workspace.name.rsplit('-',1)[-1]
    state_volume = project+'-admin-state'
    state_created = False
    driver = Path(__file__).resolve()
    admin_port,health_port = free_port(),free_port()
    compose = workspace/'docker-compose.yml'
    base = ['docker','compose','--project-directory',str(workspace),'-p',project,'-f',str(compose)]
    report = {'schema_version':1,'native_linux':True,'admin_image':command('docker','image','inspect',args.admin_image,'--format','{{.Id}}'),
              'engine_image':command('docker','image','inspect',args.engine_image,'--format','{{.Id}}')}
    try:
        workspace.chmod(0o2775)
        os.chown(workspace,1000,1000)
        (workspace/'.env').write_text('JWT_SECRET=synthetic-rig-signing-secret\nHEALTH_BIND_HOST=127.0.0.1\nHEALTH_BIND_PORT='+str(health_port)+'\n')
        os.chown(workspace/'.env',1000,1000)
        # The shipped Admin imports shared src modules from its bound checkout.
        # Use actual candidate bytes, not stub modules or a different image.
        source = driver.parents[4]/'src'
        shutil.copytree(source, workspace/'src', ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
        for directory, dirs, files in os.walk(workspace/'src'):
            os.chown(directory,1000,1000)
            for name in files:os.chown(Path(directory)/name,1000,1000)
        common = dict(network_mode='host',env_file=['.env'])
        services = {
            'admin_ui':dict(common,image=args.admin_image,container_name='admin_ui',
                environment={'PROJECT_ROOT':'/app/project','HOST_PROJECT_ROOT':str(workspace),'UVICORN_HOST':'127.0.0.1','UVICORN_PORT':str(admin_port)},
                volumes=[str(workspace)+':/app/project',str(workspace)+'/data:/app/data','/var/run/docker.sock:/var/run/docker.sock',str(driver)+':/rig.py:ro',state_volume+':/var/lib/ava-admin']),
            'ai_engine':dict(common,image=args.engine_image,command=['python','/rig.py','engine'],
                volumes=[str(workspace)+'/config:/app/config:ro',str(driver)+':/rig.py:ro'])}
        compose.write_text(json.dumps({'services':services,'volumes':{state_volume:{'external':True,'name':state_volume}}}))
        os.chown(compose,1000,1000)
        # The real entrypoint creates normal groups and drops to appuser before
        # seeding sources; this is the only fixture data writer.
        create_admin_state_volume(command,state_volume,project)
        state_created = True
        report['phase'] = 'seed'
        command('docker','run','--rm','--pull=never','-e','PROJECT_ROOT=/app/project',
                '-v',str(workspace)+':/app/project','-v',str(driver)+':/rig.py:ro',
                '-v',state_volume+':/var/lib/ava-admin',args.admin_image,
                'python','/rig.py','seed','/app/project')
        command('git','init','-q',str(workspace))
        command('git','-c','safe.directory='+str(workspace),'-C',str(workspace),'add','.env','docker-compose.yml','config/ai-agent.yaml','src')
        command('git','-c','safe.directory='+str(workspace),'-C',str(workspace),'-c','user.name=Fixture','-c','user.email=fixture@example.invalid','commit','-qm','Synthetic installation')
        # Git metadata models an installation-owner checkout, not the CI user.
        for directory,dirs,files in os.walk(workspace/'.git'):
            os.chown(directory,1000,1000)
            for name in files:os.chown(Path(directory)/name,1000,1000)
        report['phase'] = 'start_services'
        command(*base,'up','-d','--no-build','--pull','never')
        url = 'http://127.0.0.1:'+str(admin_port)
        token = None
        for _ in range(120):
            try:
                token = request(url+'/api/auth/login',body='username=fixture&password=fixture-password',form=True,timeout=2)['access_token']
                break
            except HTTPError as error:
                report['last_login'] = {'http_status':error.code,'body':error.read(2048).decode('utf-8',errors='replace')}
                time.sleep(.5)
            except (URLError,KeyError,TimeoutError) as error:
                report['last_login'] = {'error_type':type(error).__name__}
                time.sleep(.5)
        if not token:raise RuntimeError('Packaged Admin did not become ready')
        report['admin_self_identity'] = bounded_docker_evidence('inspect','admin_ui','--format',
            '{{json .Id}} {{json .Config.Hostname}} {{json .HostnamePath}}',limit=2048)
        report['admin_kernel_hostname_mount'] = bounded_docker_evidence('exec','admin_ui','python','-c',
            'from pathlib import Path; import socket; print(socket.gethostname()); '
            'print("\\n".join(line for line in Path("/proc/self/mountinfo").read_text().splitlines() if len(line.split())>4 and line.split()[4]=="/etc/hostname"))',limit=4096)
        # Wait for the actual engine handler, rather than allowing startup to
        # become a flaky unknown observation.
        for _ in range(120):
            try:
                if request('http://127.0.0.1:'+str(health_port)+'/sessions/stats')['active_calls']==0:break
            except (URLError,KeyError,TimeoutError):pass
            time.sleep(.5)
        report['phase'] = 'healthy_observations'
        healthy = request(url+'/api/upgrade-prep/8',token=token)
        report['healthy'] = healthy
        items = {row['id']:row for row in healthy['items']}
        if items['server']['state'] != 'pass':
            report['capacity_diagnostic'] = diagnose_server_refusal()
            print('Packaged capacity diagnostic', report['capacity_diagnostic'], flush=True)
        assert all(items[name]['state']=='pass' for name in ('server','ownership','accounts','config_agents','active_calls')),items
        assert items['backup']['state']=='not_observed' and items['target']['state']=='not_observed'
        assert not healthy['can_record'] and not healthy['can_upgrade']
        # A root-owned checkout with appuser-owned mutable sources is also a
        # normal supported installation. Prepare its existing two-writer spool
        # exactly once as fixture setup; the observation must repair nothing.
        os.chown(workspace,0,1000)
        for directory,dirs,files in os.walk(workspace/'.git'):
            os.chown(directory,0,1000)
            for name in files:os.chown(Path(directory)/name,0,1000)
        jobs = workspace/'.agent/updates/jobs'
        jobs.mkdir(parents=True,exist_ok=True)
        for path in (workspace/'.agent',workspace/'.agent/updates',jobs):
            os.chown(path,1000,1000);path.chmod(0o2775)
        def snapshot():
            values = {}
            for path in (workspace,*workspace.rglob('*')):
                info = path.lstat()
                values[str(path.relative_to(workspace))] = [info.st_ino,info.st_mode,info.st_uid,info.st_gid,
                    info.st_mtime_ns,info.st_ctime_ns,hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None]
            return values
        before = snapshot()
        result = command('docker','exec','--user','1000:1000','admin_ui','python','-c',
            'import json;from services.upgrade_prep_ownership import observe;print(json.dumps(observe("/app/project")))')
        report['root_owned_inventory'] = json.loads(result)
        assert report['root_owned_inventory']['state']=='pass'
        assert before==snapshot(), 'Ownership observation mutated its input'
        report['root_owned_inventory_unchanged'] = True
        report['phase'] = 'root_owned_observations'
        rooted = request(url+'/api/upgrade-prep/8',token=token)
        report['root_owned'] = rooted
        root_items = {row['id']:row for row in rooted['items']}
        assert all(root_items[name]['state']=='pass' for name in ('server','ownership','accounts','config_agents','active_calls')),root_items
        assert not rooted['can_record'] and not rooted['can_upgrade']
        # A stopped/mismatched sibling is still refused. Its failure must not
        # erase independently readable account/config/ownership evidence.
        report['phase'] = 'stopped_engine_observations'
        command(*base,'stop','ai_engine')
        fault = request(url+'/api/upgrade-prep/8',token=token)
        report['stopped_engine'] = fault
        rows = {row['id']:row for row in fault['items']}
        assert rows['active_calls']['state']=='not_observed'
        assert all(rows[name]['state']=='pass' for name in ('ownership','accounts','config_agents'))
        assert not fault['can_record'] and not fault['can_upgrade']
        report['passed'] = True
        report['phase'] = 'complete'
    except BaseException as error:
        report['passed'] = False
        report['fixture_error'] = str(error)[-4096:]
        raise
    finally:
        # Only this disposable fixture exists as admin_ui (verified up front).
        # Capture startup failures before collection without an unbounded log read.
        logs = bounded_docker_evidence('logs','--tail','100','admin_ui')
        if not report.get('passed'):
            report['admin_process_state'] = bounded_docker_evidence('inspect','admin_ui','--format',
                '{{json .State}}',limit=4096)
            report['synthetic_startup_log'] = logs
        report['diagnostics'] = [line for line in logs.splitlines() if 'prepare8_phase=' in line or 'prepare8_result=' in line or 'prepare8_profile=' in line]
        subprocess.run([*base,'down','--remove-orphans'],capture_output=True,timeout=120)
        try:
            if state_created:
                remove_admin_state_volume(command,state_volume,project)
                report['admin_state_volume_removed'] = True
        except Exception as cleanup_error:
            report['passed'] = False
            report['cleanup_error'] = str(cleanup_error)[-4096:]
            raise
        finally:
            Path(args.output).write_text(json.dumps(report,indent=2)+'\n')
            shutil.rmtree(workspace)
    print(json.dumps({'passed':True,'healthy_pass_items':5,'backup':'not_observed','target':'not_observed'}))


if __name__=='__main__':
    if len(sys.argv)>1 and sys.argv[1]=='engine':engine()
    elif len(sys.argv)>1 and sys.argv[1]=='seed':seed(Path(sys.argv[2]))
    else:
        parser = argparse.ArgumentParser()
        parser.add_argument('--admin-image',required=True)
        parser.add_argument('--engine-image',required=True)
        parser.add_argument('--output',required=True)
        qualify(parser.parse_args())
