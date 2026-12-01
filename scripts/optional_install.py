#!/usr/bin/env python3
"""One locked optional-package installer; Docker and Core retain separate ownership."""
import argparse
import copy
import json
import os
import posixpath
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

from optional_rollback import materialize, read_manifest

LIVE = '/var/lib/ava-bot/harness'
REFUSAL = 'refused: preceding definition not retained'


class Refused(RuntimeError):
    pass


class UnsafeLayout(RuntimeError):
    def __init__(self):
        super().__init__('Optional assistant state has an unsupported mount layout; existing services were not changed.')


def flag(value, default=True):
    if value is None:
        return default
    value = str(value).strip().lower()
    if value not in ('true','1','yes','on','false','0','no','off'):
        raise ValueError('optional service enabled setting must be true or false')
    return value in ('true','1','yes','on')


def harness_enabled(intent):
    return intent['agent']['installed'] and flag(intent.get('AVA_AGENT_ENABLED'))


def atomic_json(path, value):
    fd, staged = tempfile.mkstemp(prefix='.'+path.name+'.', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump(value, stream, sort_keys=True, allow_nan=False)
            stream.write('\n'); stream.flush(); os.fsync(stream.fileno())
        os.replace(staged, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try: os.fsync(directory)
        finally: os.close(directory)
    finally:
        if os.path.exists(staged): os.unlink(staged)


class Runtime:
    def __init__(self, root):
        self.root = Path(root)
        self.compose = [os.environ['AAVA_COMPOSE_BIN']] if os.getenv('AAVA_COMPOSE_BIN') else ['docker','compose']
        self.docker = os.getenv('AAVA_DOCKER_BIN','docker')
        tag = subprocess.run(['git','describe','--exact-match','--tags','HEAD'], cwd=root, capture_output=True,text=True).stdout.strip()
        self.release = tag if re.fullmatch(r'v?\d+\.\d+\.\d+(?:[.-][0-9A-Za-z.-]+)?',tag) else None
        os.environ['AVA_BOT_IMAGE_TAG'] = self.release or 'source'
        self.config = json.loads(self._run([*self.compose,'--profile','*','config','--format','json']))
        self.project = self.config['name']
        self.image = None

    def _run(self, argv, payload=None, *, json_result=False):
        result = subprocess.run(argv, cwd=self.root, text=True, input=json.dumps(payload) if payload is not None else None,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if result.returncode:
            # Docker/Compose errors may contain expanded settings. Optional outcome
            # recording sanitizes this fixed phase message; raw config is never printed.
            raise RuntimeError('optional command failed: '+('Core journal' if 'exec' in argv else Path(argv[0]).name))
        return json.loads(result.stdout) if json_result else result.stdout.strip()

    def containers(self, service):
        ids = self._run([self.docker,'ps','-aq','--filter','label=com.docker.compose.project='+self.project,
                         '--filter','label=com.docker.compose.service='+service]).split()
        return self._run([self.docker,'inspect',*ids], json_result=True) if ids else []

    def volume(self, logical):
        return self.config['volumes'][logical].get('name',self.project+'_'+logical)

    def legacy_volume_exists(self):
        # A definition in Compose is not a volume. Query the labelled physical
        # resource; never infer installation just from current YAML defaults.
        names = self._run([self.docker,'volume','ls','-q','--filter','label=com.docker.compose.project='+self.project,
                           '--filter','label=com.docker.compose.volume=agent_private']).split()
        return bool(names)

    def core(self, request):
        return self._run([*self.compose,'exec','-T','--user','1000:1000','admin_ui','python3','-m',
                          'services.optional_migrations'], request, json_result=True)

    def build(self):
        self._run([*self.compose,'pull' if self.release else 'build','ava_bot'])
        image = self.config['services']['ava_bot']['image']
        self.image = self._run([self.docker,'image','inspect','--format','{{.Id}}',image])
        if not re.fullmatch('sha256:[a-f0-9]{64}',self.image):
            raise RuntimeError('package image identity is not immutable')
        return self.image

    def _image(self):
        if self.image:
            return self.image
        # Reconciliation/repair uses the local current package, never a pull or
        # mutable image retag; a build occurs before any normal cutover stop.
        image = self.config['services']['ava_bot']['image']
        self.image = self._run([self.docker,'image','inspect','--format','{{.Id}}',image])
        if not re.fullmatch('sha256:[a-f0-9]{64}',self.image):
            raise RuntimeError('no local package image for reconciliation')
        return self.image

    def quiesce_workers(self):
        # A killed host Docker CLI can leave its daemon-side one-off running
        # after the host flock is released. Verify ownership again after lookup;
        # ordinary Compose containers, including this project's, are never swept.
        ids=self._run([self.docker,'ps','-q','--filter','label=com.ava.optional.project='+self.project,
                       '--filter','label=com.ava.optional.owner=installer-v1']).split()
        if not ids:return
        rows=self._run([self.docker,'inspect',*ids],json_result=True)
        owned=[]
        for row in rows:
            labels=row.get('Config',{}).get('Labels',{}) or {}
            if (labels.get('com.ava.optional.project')==self.project
                    and labels.get('com.ava.optional.owner')=='installer-v1'
                    and labels.get('com.ava.optional.role') in ('worker','prepare')
                    and row.get('State',{}).get('Running')):
                owned.append(row['Id'])
        if owned:self._run([self.docker,'stop','--time','15',*owned])

    def prepare(self, back_volume=None):
        volumes = [(self.volume('bot_private'),'/var/lib/ava-bot','0700'),
                   (self.volume('bot_public'),'/run/ava-chat-public','0755'),
                   (self.volume('agent_public'),'/run/ava-agent-public','0755')]
        if back_volume:
            self._run([self.docker,'volume','create','--label','com.docker.compose.project='+self.project,
                       '--label','com.docker.compose.volume=agent_private_rollback',back_volume])
            volumes = [(back_volume,'/rollback','0700')]
        command = [self.docker,'run','--rm','--label','com.ava.optional.project='+self.project,
                   '--label','com.ava.optional.owner=installer-v1','--label','com.ava.optional.role=prepare','--network','none','--user','0:0','--cap-drop','ALL',
                   '--cap-add','CHOWN','--cap-add','FOWNER']
        for name,target,_ in volumes:
            command += ['--mount',f'type=volume,src={name},dst={target}']
        code = 'import os; '+ '; '.join(f'os.chown({target!r},1000,1000); os.chmod({target!r},0o{mode})' for _,target,mode in volumes)
        self._run([*command,'--entrypoint','python3',self._image(),'-c',code])

    def worker(self, request, *, source_volume=None, back_volume=None):
        command = [self.docker,'run','--rm','-i','--label','com.ava.optional.project='+self.project,
                   '--label','com.ava.optional.owner=installer-v1','--label','com.ava.optional.role=worker','--network','none','--user','1000:1000','--cap-drop','ALL',
                   '--security-opt','no-new-privileges:true','--mount',f'type=volume,src={self.volume("bot_private")},dst=/var/lib/ava-bot']
        request = dict(request)
        if source_volume:
            command += ['--mount',f'type=volume,src={source_volume},dst=/legacy']
            request['source'] = '/legacy'
        if back_volume:
            command += ['--mount',f'type=volume,src={back_volume},dst=/rollback']
            request.update(root='/rollback',live_name='state')
        return self._run([*command,'--entrypoint','python3',self._image(),'-m','ava_bot.migration'], request, json_result=True)

    def stop(self, service):
        ids = [row['Id'] for row in self.containers(service) if row['State']['Running']]
        if ids:
            self._run([self.docker,'stop','--time','60',*ids])

    def start(self, compose, *, restore=False):
        if not compose['services']:
            return
        path = self.root / ('compose.ava-agent-legacy.yml' if restore else '.ava-optional-package.json')
        atomic_json(path, compose)
        self._run([*self.compose,'-p',self.project,'-f',str(path),'--profile','*','up','-d','--no-deps',
                   '--no-build','--pull','never','--force-recreate',*compose['services']])

    @staticmethod
    def sleep(seconds):
        time.sleep(seconds)


class Installer:
    def __init__(self, backend):
        self.b = backend
        self.config = backend.config
        self.root = backend.root
        self.manifest = None
        self.intent = None
        self.image = None
        self.operation = None
        self.started_package = False
        self.legacy_transition = False

    def core(self, action, **values):
        return self.b.core({'action':action,**values})

    def worker(self, action, **values):
        return self.b.worker({'action':action,**values})

    def source_volume(self, facts):
        # Validate the retained container's complete state boundary, including
        # mounts invisible inside a worker that mounts only the outer volume.
        if not self.manifest:raise Refused(REFUSAL)
        compose=self.manifest['compose']
        root='/var/lib/ava-agent'
        mounts=[]
        for mount in compose['services'].get('ava_agent',{}).get('volumes',[]):
            if not isinstance(mount,dict) or not isinstance(mount.get('target'),str):
                raise UnsafeLayout()
            target=posixpath.normpath(mount['target'])
            if target.startswith(root+'/'):
                raise UnsafeLayout()
            if target==root:
                # The pinned old image/P3 override require the literal fixed
                # mount. Normalize only for refusing hidden descendants/aliases.
                if mount['target']!=root:raise UnsafeLayout()
                mounts.append(mount)
        if len(mounts)!=1 or mounts[0].get('type')!='volume' or mounts[0].get('read_only',False):
            raise UnsafeLayout()
        latest=facts.get('latest')
        if latest and latest['authoritative'].startswith('legacy:'):
            return latest['authoritative'].split(':',1)[1]
        logical=mounts[0]['source']
        return compose['volumes'][logical].get('name',self.config['name']+'_'+logical)

    def discover(self, facts, *, enable=False):
        rows = {name:self.b.containers(name) for name in ('ava_bot','ava_agent')}
        prior = json.loads(facts['latest']['intent_json']) if facts.get('latest') else None
        authoritative = facts['latest']['authoritative'] if facts.get('latest') else None
        legacy = bool(rows['ava_agent'] and any(row['State']['Running'] for row in rows['ava_agent']))
        legacy = legacy or bool(authoritative and authoritative.startswith('legacy:'))
        if authoritative is None:
            legacy = legacy or bool(facts['agent'].get('first_bootstrapped_at')) or self.b.legacy_volume_exists()
        if legacy or rows['ava_agent'] or (prior and prior.get('legacy_layout')):
            path = self.root / '.ava-rollback-ag2.json'
            if not path.is_file() or path.is_symlink():
                raise Refused(REFUSAL)
            self.manifest = read_manifest(path)
            self.source_volume(facts)  # Validate every retained legacy layout before any mutation.
        self.legacy_transition = legacy
        environment = self.config['services']['ava_bot'].get('environment',{})
        bot_enabled = flag(environment.get('AVA_BOT_ENABLED'))
        agent_enabled = flag(environment.get('AVA_AGENT_ENABLED'))
        agent_installed = bool(enable or (prior and prior['agent']['installed']) or (legacy and facts['agent'].get('first_bootstrapped_at')) or rows['ava_agent'])
        intent = {'bot':{'installed':bool(rows['ava_bot']) or bool(facts['bot'].get('first_connected_at')),
                         'running':any(row['State']['Running'] for row in rows['ava_bot']), 'disabled':not bot_enabled},
                  'agent':{'installed':agent_installed,
                           'running':any(row['State']['Running'] for row in rows['ava_agent']), 'disabled':not agent_enabled},
                  'AVA_AGENT_ENABLED':environment.get('AVA_AGENT_ENABLED'), 'tools_enabled':facts['tools_enabled']}
        legacy_restore = (materialize(self.manifest,legacy_volume=self.source_volume(facts))
                          if legacy and authoritative and authoritative.startswith('legacy:')
                          and 'ava_agent' in self.manifest['compose']['services'] else
                          self.manifest['compose'] if legacy else None)
        restore = copy.deepcopy(legacy_restore if legacy else {
            'services':{'ava_bot':self.config['services']['ava_bot']},
            'volumes':self.config.get('volumes',{}),'networks':self.config.get('networks',{})})
        running = {name for name in rows if any(row['State']['Running'] for row in rows[name])}
        restore['services'] = {name:service for name,service in restore['services'].items() if name in running}
        for name,service in restore['services'].items():
            service.pop('build',None)
            service['image'] = rows[name][0]['Image']
        intent['restore_compose'] = restore
        intent['legacy_layout'] = bool(legacy or (prior and prior.get('legacy_layout')))
        intent['restore_harness'] = bool(authoritative=='harness' and prior and harness_enabled(prior))
        intent['legacy_running'] = prior.get('legacy_running',{}) if prior else {
            'ava_bot':intent['bot']['running'],'ava_agent':intent['agent']['running']}
        self.intent = intent
        return intent

    def reconcile(self):
        facts = self.core('recover-drain')
        operation = facts.get('latest')
        if operation and operation['state'] in ('started','publishing'):
            back_volume = operation['destination'].split(':',1)[1] if operation['direction']=='back' else None
            result = self.b.worker({'action':'recover','operation':operation},back_volume=back_volume)
            if result['outcome']=='resume':
                operation = self.core('publishing',id=operation['id'],displaced_path=LIVE+'.displaced.'+str(operation['epoch']))
                live = self.b.worker({'action':'publish','operation':operation},back_volume=back_volume)
                self.core('complete',id=operation['id'],marker=live)
            elif result['outcome']=='complete':
                self.core('complete',id=operation['id'],marker=result['marker'])
            else:
                self.core('fail',id=operation['id'])
            self.core('clear-drain',id=operation['id'])
            facts = self.core('snapshot')
        self.worker('receipt',latest=facts.get('latest'),completed=facts.get('completed'))
        return facts

    def begin(self, *, kind, direction, source, destination, authoritative):
        facts = self.core('snapshot')
        self.operation = self.core('begin',kind=kind,direction=direction,source=source,destination=destination,
            install_id=facts['bot']['install_id'],authoritative=authoritative,manifest_sha256=None,intent=self.intent)
        # The first durable action after started, before drain/stop/copy/displacement.
        self.worker('invalidate')
        return self.operation

    def publish(self, operation, *, source_volume=None, back_volume=None, source=None):
        request = {'action':'stage'}
        if source: request['source']=source
        digest = self.b.worker(request,source_volume=source_volume,back_volume=back_volume)['digest']
        if operation['kind']=='migrate':
            operation = self.core('bind',id=operation['id'],digest=digest)
        self.b.worker({'action':'seal','operation':operation,'intent':self.intent},back_volume=back_volume)
        operation = self.core('publishing',id=operation['id'],displaced_path=None if back_volume else LIVE+'.displaced.'+str(operation['epoch']))
        live = self.b.worker({'action':'publish','operation':operation},back_volume=back_volume)
        self.operation = self.core('complete',id=operation['id'],marker=live)
        if operation['direction']=='forward':
            self.worker('receipt',latest=self.operation,completed=self.operation)
        return self.operation

    def wait_ready(self, intent, before, started, *, legacy=False):
        timeout = max(0,float(os.getenv('AAVA_AGENT_READY_TIMEOUT','90')))
        interval = max(0.01,float(os.getenv('AAVA_AGENT_READY_INTERVAL','3')))
        deadline = time.monotonic()+timeout
        while True:
            target=copy.deepcopy(intent)
            if legacy:
                matrix=intent.get('legacy_running',{})
                target['bot']['disabled']=intent['bot']['disabled'] or not matrix.get('ava_bot',False)
                target['agent']['installed']=intent['agent']['installed'] and matrix.get('ava_agent',False)
            state = self.core('readiness',intent=target,after_generation=before,started_at=started)['state']
            if state==0:return
            if state==4:raise RuntimeError('AVA Bot and Core are incompatible versions')
            remaining=deadline-time.monotonic()
            if remaining<=0:raise RuntimeError('AVA Bot did not report ready within the readiness deadline')
            self.b.sleep(min(interval,remaining))

    def back(self, *, force=False, restore=True):
        facts = self.core('snapshot')
        if not self.manifest:
            self.manifest = read_manifest(self.root/'.ava-rollback-ag2.json')
        self.source_volume(facts)  # A back target must obey the same fixed-root boundary.
        epoch = (facts['latest']['epoch'] if facts['latest'] else 0)+1
        volume = self.config['name']+'_agent_private_r'+str(epoch)
        # Destination-only preparation occurs before started; the first durable
        # post-start action is receipt invalidation by the uid1000 worker.
        self.b.prepare(back_volume=volume)
        operation = self.begin(kind='migrate',direction='back',source=LIVE,destination='legacy:'+volume,authoritative='harness')
        self.core('drain',id=operation['id'])
        if force:
            print('Forced copy: in-flight turns are copied and may restart or time out under the old agent.',file=sys.stderr)
        deadline = time.monotonic()+max(0,float(os.getenv('AAVA_AGENT_DRAIN_TIMEOUT','900')))
        while not force and self.core('snapshot')['active']:
            if time.monotonic()>=deadline:
                print('Drain deadline reached: in-flight turns are copied and may restart or time out under the old agent.',file=sys.stderr)
                break
            self.b.sleep(min(3,max(0,deadline-time.monotonic())))
        self.b.stop('ava_bot')
        operation = self.publish(operation,back_volume=volume,source=LIVE)
        if restore:
            running = [name for name,value in self.intent['legacy_running'].items() if value and name in self.manifest['compose']['services']]
            override = materialize(self.manifest,legacy_volume=volume if 'ava_agent' in running else None,services=running)
            before = self.core('snapshot')['agent']['generation'];started = time.time()
            self.b.start(override,restore=True)
            self.wait_ready(self.intent,before,started,legacy=True)
        if restore:self.core('clear-drain',id=operation['id'])
        return volume

    def restore_failed_operation(self, *, rollback=False):
        """Restore from current data, then record failure as its own operation."""
        facts = self.core('snapshot')
        if facts.get('latest') and facts['latest']['state'] in ('started','publishing'):
            self.core('fail',id=facts['latest']['id'])
            facts = self.core('snapshot')
        restore = self.intent['restore_compose']
        current = facts.get('latest')
        history = bool(self.intent.get('legacy_layout'))
        if (history and current and current['authoritative']=='harness'
                and (self.started_package or self.legacy_transition)):
            if not self.manifest:self.manifest=read_manifest(self.root/'.ava-rollback-ag2.json')
            volume = self.back(force=True,restore=False)
            if self.legacy_transition:
                running=[name for name,value in self.intent['legacy_running'].items() if value and name in self.manifest['compose']['services']]
                restore=materialize(self.manifest,legacy_volume=volume if 'ava_agent' in running else None,services=running)
        facts = self.core('snapshot')
        authority = facts['latest']['authoritative'] if facts.get('latest') else 'none'
        # When the captured predecessor is already the combined package, a
        # compensating forward copy makes the fresh back volume's latest writes
        # available to that package before it is restored. Nothing is rewound.
        if authority.startswith('legacy:') and 'ava_agent' not in restore['services'] and 'ava_bot' in restore['services']:
            volume=authority.split(':',1)[1]
            self.b.stop('ava_agent')
            operation=self.begin(kind='migrate',direction='forward',source=authority,destination=LIVE,authoritative=authority)
            self.publish(operation,source_volume=volume)
        facts=self.core('snapshot')
        authority=facts['latest']['authoritative'] if facts.get('latest') else 'none'
        previous_owner = facts['agent'].get('draining_operation_id')
        self.intent['restore_outcome']={'running':{name:bool(name in restore['services']) for name in ('ava_bot','ava_agent')}}
        operation=self.begin(kind='migrate',direction='forward',source=authority,destination=LIVE,authoritative=authority)
        try:
            self.b.stop('ava_bot')
            if 'ava_agent' not in restore['services']:self.b.stop('ava_agent')
            # Mark the non-publishing restore attempt failed before re-issuing a
            # receipt supported by the preceding completed copy. Open operations
            # can never re-authorize an older marker.
            self.core('fail',id=operation['id'])
            facts=self.core('snapshot')
            self.worker('receipt',latest=facts.get('latest'),completed=facts.get('completed'))
            before=facts['agent']['generation'];started=time.time()
            self.b.start(restore,restore=True)
            if restore['services']:
                if 'ava_agent' in restore['services']:
                    self.wait_ready(self.intent,before,started,legacy=True)
                else:
                    restored_intent=copy.deepcopy(self.intent)
                    restored_intent['agent']['installed']=self.intent.get('restore_harness',False)
                    self.wait_ready(restored_intent,before,started)
        finally:
            latest=self.core('snapshot')['latest']
            if latest['id']==operation['id'] and latest['state'] in ('started','publishing'):
                self.core('fail',id=operation['id'])
            # Ownership, not a blind reset: a still-open unrelated operation is
            # never released by this handler.
            self.core('clear-drain',id=previous_owner or operation['id'])

    def run(self, *, enable_harness=False, repair=False, back=False, force=False):
        self.operation = None
        self.started_package = False
        # This host-side refusal also works against a preceding Core that does
        # not yet ship the journal helper. Labels identify existence only.
        retained=self.root/'.ava-rollback-ag2.json'
        if (self.b.containers('ava_agent') or self.b.legacy_volume_exists()) and (not retained.is_file() or retained.is_symlink()):
            raise Refused(REFUSAL)
        facts = self.core('snapshot')
        self.discover(facts,enable=enable_harness)
        # Nothing above this point mutates containers, volumes, images or journal.
        if repair and not harness_enabled(self.intent):
            print('AVA harness deliberately disabled; channels unchanged.')
            return
        if back and not self.manifest:
            path = self.root/'.ava-rollback-ag2.json'
            if not path.is_file() or path.is_symlink():raise Refused(REFUSAL)
            self.manifest = read_manifest(path)
            self.source_volume(facts)
        self.b.quiesce_workers()
        self.core('recover-drain')
        self.image = self.b.build() if not repair else self.b._image()
        self.b.prepare()
        facts = self.reconcile()
        if back:
            if facts.get('latest') and facts['latest']['authoritative'].startswith('legacy:'):
                # Copy completion can precede a host crash before the old target
                # starts. Reuse current legacy data, never copy stale harness data
                # over it, and finish the captured target startup/readiness proof.
                volume=self.source_volume(facts)
                running=[name for name,value in self.intent['legacy_running'].items() if value and name in self.manifest['compose']['services']]
                override=materialize(self.manifest,legacy_volume=volume if 'ava_agent' in running else None,services=running)
                before=facts['agent']['generation'];started=time.time()
                self.b.start(override,restore=True)
                self.wait_ready(self.intent,before,started,legacy=True)
                return volume
            try:return self.back(force=force)
            except Exception:
                self.restore_failed_operation(rollback=True)
                raise
        completed = facts.get('completed')
        authority = facts['latest']['authoritative'] if facts.get('latest') else None
        try:
            if authority=='harness' and completed and completed['direction']=='forward':
                self.worker('intent',intent=self.intent)
                self.core('intent',id=completed['id'],intent=self.intent)
            else:
                legacy_source = self.source_volume(facts) if self.legacy_transition else None
                operation = self.begin(kind='migrate' if legacy_source else 'initialize',direction='forward',
                    source='legacy:'+legacy_source if legacy_source else 'none',destination=LIVE,
                    authoritative='legacy:'+legacy_source if legacy_source else 'none')
                if legacy_source:self.b.stop('ava_agent')
                self.b.stop('ava_bot')
                self.publish(operation,source_volume=legacy_source)
            before = self.core('snapshot')['agent']['generation'];started = time.time()
            if self.intent['bot']['disabled'] and not harness_enabled(self.intent):
                self.b.stop('ava_bot');print('AVA Bot disabled.');return
            package = {'services':{'ava_bot':copy.deepcopy(self.config['services']['ava_bot'])},
                       'volumes':self.config.get('volumes',{}),'networks':self.config.get('networks',{})}
            package['services']['ava_bot'].pop('build',None)
            package['services']['ava_bot']['image'] = self.image
            self.started_package = True
            self.b.start(package)
            self.wait_ready(self.intent,before,started)
            latest = self.core('snapshot')['completed']
            if latest:self.worker('cleanup',operation=latest)
            print('AVA Bot started.')
        except Exception:
            # A failure before journal started is mutation-free except the build.
            if self.operation or self.started_package:
                self.restore_failed_operation()
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--enable-harness',action='store_true')
    parser.add_argument('--repair-harness',action='store_true')
    parser.add_argument('--drain',action='store_true',help='drain and copy back to the pinned preceding services')
    parser.add_argument('--force',action='store_true',help='copy active turns; they may restart or time out under the old agent')
    parser.add_argument('--installed',action='store_true',help=argparse.SUPPRESS)
    args = parser.parse_args()
    try:
        runtime = Runtime(Path(__file__).resolve().parents[1])
        if args.installed:
            print('true' if runtime.containers('ava_bot') or runtime.containers('ava_agent') else 'false')
            return 0
        Installer(runtime).run(enable_harness=args.enable_harness,
            repair=args.repair_harness,back=args.drain,force=args.force)
    except Refused:
        print(REFUSAL,file=sys.stderr)
        return 5
    except (OSError,ValueError,RuntimeError,KeyError) as exc:
        print(str(exc) if isinstance(exc,RuntimeError) else 'Optional installation refused invalid local state.',file=sys.stderr)
        return 1
    return 0


if __name__=='__main__':
    raise SystemExit(main())
