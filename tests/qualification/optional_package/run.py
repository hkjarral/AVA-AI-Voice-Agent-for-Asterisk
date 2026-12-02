"""Own one offline rig and retain evidence. No shared names or broad Docker cleanup."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

from rig import configuration, GATE, complete_gate, project_store, project_mount_option

SOURCE = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(SOURCE / 'scripts'))


class Rig:
    def __init__(self, directory, admin_image, package_image, prefix="10.253.240"):
        self.directory = directory.resolve()
        self.directory.mkdir(parents=True, exist_ok=False)
        self.project = 'ava-qualification-synthetic-' + uuid.uuid4().hex[:10]
        self.results = {}
        images = [self.docker('image', 'inspect', '--format', '{{.Id}}', image)
                  for image in (admin_image, package_image)]
        self.config = configuration(self.project, str(self.directory), str(SOURCE), *images, prefix=prefix)
        self.compose_path = self.directory / 'compose.json'
        kind, source = project_store(self.config, self.directory)
        if kind == 'bind':
            Path(source).mkdir(mode=0o755, exist_ok=False)
        self.save_config()
        shim = self.directory / 'compose'
        # Arguments are fixed paths produced here, not shell-interpolated operator data.
        import shlex
        shim.write_text('#!/bin/sh\nfor arg in "$@"; do\n  case "$arg" in -f|--file|--file=*) exec docker compose "$@" ;; esac\ndone\nexec docker compose -f ' + shlex.quote(str(self.compose_path)) + ' "$@"\n')
        shim.chmod(0o700)
        self.shim = shim
        self.record('identity', {'project': self.project, 'images': images,
            'head': subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=SOURCE, capture_output=True, text=True, check=True).stdout.strip()})

    @classmethod
    def attach(cls, directory):
        rig = cls.__new__(cls)
        rig.directory = Path(directory).resolve()
        rig.compose_path = rig.directory / 'compose.json'
        rig.config = json.loads(rig.compose_path.read_text())
        rig.project = rig.config['name']
        if not rig.project.startswith('ava-qualification-synthetic-'):
            raise ValueError('only an owned disposable qualification project may be attached')
        if any(not value['name'].startswith(rig.project + '_') for value in rig.config['volumes'].values()):
            raise ValueError('qualification volume ownership mismatch')
        project_store(rig.config, rig.directory)
        rig.shim = rig.directory / 'compose'
        rig.results = {}
        return rig

    def record(self, name, data):
        (self.directory / (name + '.json')).write_text(json.dumps(data, indent=2, sort_keys=True) + '\n')

    def command(self, argv, *, payload=None):
        result = subprocess.run(argv, input=payload, text=True, capture_output=True)
        with (self.directory / 'commands.log').open('a') as log:
            log.write(json.dumps(argv) + '\n' + result.stdout + result.stderr + '\n')
        if result.returncode:
            raise RuntimeError('qualification command failed; see retained commands.log')
        return result.stdout.strip()

    def docker(self, *args, payload=None):
        return self.command(['docker', *args], payload=payload)

    def compose(self, *args):
        return self.docker('compose', '-f', str(self.compose_path), *args)

    def save_config(self):
        self.compose_path.write_text(json.dumps(self.config, indent=2) + '\n')

    def exec(self, service, code):
        return self.compose('exec', '-T', service, 'python', '-c', code)

    def query(self, sql):
        code = 'import json;from services.accounts import AccountStore;d=AccountStore()._connect();print(json.dumps([dict(r) for r in d.execute(' + repr(sql) + ')]))'
        return json.loads(self.exec('admin_ui', code))

    def wait(self, check, timeout=90):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                result = check()
                if result:
                    return result
            except (RuntimeError, ValueError, IndexError, KeyError):
                pass
            time.sleep(.5)
        raise AssertionError('qualification readiness deadline expired')

    def prepare(self):
        self.compose('create', '--no-build', *self.config['services'])
        args = ['run', '--rm', '--network', 'none', '--label', 'com.ava.qualification.project=' + self.project,
            '--user', '0:0', '--cap-drop', 'ALL', '--cap-add', 'CHOWN', '--cap-add', 'FOWNER']
        names = [n for n in self.config['volumes'] if n != 'agent_private' or 'ava_agent' in self.config['services']]
        for name in names:
            args += ['--mount', 'type=volume,src=' + self.config['volumes'][name]['name'] + ',dst=/vol/' + name]
        code = 'import os;' + ';'.join("os.chown('/vol/" + name + "',1000,1000);os.chmod('/vol/" + name + "',0o" + ('700' if name in ('admin_state', 'bot_private', 'agent_private') else '755') + ')' for name in names)
        if project_store(self.config, self.directory)[0] == 'bind':
            args += ['--mount', project_mount_option(self.config, self.directory, '/vol/project-store')]
            code += ";os.chown('/vol/project-store',1000,1000);os.chmod('/vol/project-store',0o755)"
        self.docker(*args, '--entrypoint', 'python', self.config['services']['ava_bot']['image'], '-c', code)
        self.compose('start', 'namespace', 'peers', 'docker_proxy', 'engine', 'admin_ui')
        self.wait(lambda: self.exec('admin_ui', "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:3003/health').status)") == '200')
        self.wait(lambda: self.exec('admin_ui', "import urllib.request;print(urllib.request.urlopen(__import__('os').getenv('QUALIFICATION_PEER_ORIGIN', 'http://10.253.240.5:9090')+'/fixture/state').status)") == '200')
        self.compose('exec', '-T', 'admin_ui', 'python', '/fixture/seed.py')

    def install(self, **kwargs):
        from optional_install import Runtime, Installer
        rig = self
        class EvidenceRuntime(Runtime):
            def _run(self, argv, payload=None, *, json_result=False):
                result = subprocess.run(argv, cwd=self.root, text=True,
                    input=json.dumps(payload) if payload is not None else None,
                    capture_output=True)
                with (rig.directory / 'installer-commands.log').open('a') as log:
                    log.write(json.dumps({'argv': argv, 'payload': payload, 'returncode': result.returncode}) + '\n')
                    log.write(result.stdout + result.stderr + '\n')
                if result.returncode:
                    raise RuntimeError('real installer command failed; see installer-commands.log')
                return json.loads(result.stdout) if json_result else result.stdout.strip()
        old = os.environ.get('AAVA_COMPOSE_BIN')
        os.environ['AAVA_COMPOSE_BIN'] = str(self.shim)
        try:
            with (self.directory / '.ava-optional.lock').open('a') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                return Installer(EvidenceRuntime(self.directory)).run(**kwargs)
        finally:
            if old is None:
                os.environ.pop('AAVA_COMPOSE_BIN', None)
            else:
                os.environ['AAVA_COMPOSE_BIN'] = old

    def scenario(self, name):
        output = self.compose('exec', '-T', 'admin_ui', 'python', '/fixture/scenario.py', name)
        rows = [json.loads(line) for line in output.splitlines() if line.startswith('{')]
        self.record('scenario-' + name, rows)
        return rows

    def capture(self):
        for service in self.config['services']:
            try:
                (self.directory / (service + '.log')).write_text(self.compose('logs', '--no-color', service))
            except RuntimeError:
                pass
        try:
            self.record('snapshot', {'agent': self.query('SELECT * FROM agent_install'),
                'migrations': self.query('SELECT * FROM optional_migrations'),
                'schema': self.query('PRAGMA user_version')})
        except RuntimeError:
            self.record('snapshot', {'result': 'unavailable'})
        self.record('gate', {name: self.results.get(name, {'result': 'not_run'}) for name in GATE})

    def cleanup(self):
        # Only this exact resolved Compose project. No prune, name glob or shared image deletion.
        self.compose('down', '--volumes', '--remove-orphans')
        # Rollback volumes the real installer created carry this project's exact Compose label.
        left = self.docker('volume', 'ls', '-q', '--filter', 'label=com.docker.compose.project=' + self.project).split()
        owned = [v for v in left if v.startswith(self.project + '_')]
        if owned:
            self.docker('volume', 'rm', *owned)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', required=True, type=Path)
    parser.add_argument('--admin-image', required=True)
    parser.add_argument('--package-image', required=True)
    parser.add_argument('--prefix', default='10.253.240', help='Private 10/8 /29 prefix for independent disposable rigs.')
    parser.add_argument('--smoke', action='store_true', help='Run only native smoke scenarios; never claims a qualification gate.')
    parser.add_argument('--keep', action='store_true', help='Keep the failed/successful rig for inspection; never a qualification pass.')
    args = parser.parse_args()
    rig = Rig(args.directory, args.admin_image, args.package_image, prefix=args.prefix)
    try:
        rig.prepare()
        rig.install(enable_harness=True)
        for name in ('answer', 'action', 'native_channels', 'engine_auth'):
            rig.scenario(name)
        if not args.smoke and not complete_gate(rig.results):
            raise RuntimeError('qualification incomplete; gate.json identifies every missing proof')
    finally:
        try:
            rig.capture()
        finally:
            if not args.keep:
                rig.cleanup()


if __name__ == '__main__':
    main()
