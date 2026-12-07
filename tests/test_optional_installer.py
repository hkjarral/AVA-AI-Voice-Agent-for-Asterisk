"""The shipped transaction coordinator against real journal and filesystem workers."""
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import sys
import time

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'admin_ui/backend'))
from services import optional_migrations as journal
from ava_bot.migration import VolumeTransaction, marker
from ava_bot.harness.store import SCHEMA
import optional_install


class Backend:
    def __init__(self, tmp_path, *, legacy=False, installed=True, enabled='true'):
        self.root=tmp_path
        self.config={'name':'synthetic','services':{'ava_bot':{'image':'package:source','environment':{'AVA_BOT_ENABLED':'true','AVA_AGENT_ENABLED':enabled}}},
                     'volumes':{'bot_private':{'name':'synthetic_bot'},'agent_private':{'name':'synthetic_agent'}},'networks':{}}
        self.events=[]; self.image='sha256:'+'b'*64; self.failure=None; self.legacy=legacy
        self.rows={'ava_bot':[{'Id':'bot-id','Image':'sha256:'+'a'*64,'State':{'Running':installed}}] if installed else [],
                   'ava_agent':[{'Id':'agent-id','Image':'sha256:'+'c'*64,'State':{'Running':True}}] if legacy else []}
        self.facts={'bot':{'install_id':'synthetic-install','first_connected_at':1 if installed else None,'last_seen_at':time.time(),'enabled':1},
                    'agent':{'generation':4,'health':'bootstrapped','api_version':1,'last_seen_at':time.time(),'first_bootstrapped_at':1 if legacy else None},
                    'tools_enabled':True,'active':0,'available':True}
        self.db=sqlite3.connect(':memory:'); self.db.row_factory=sqlite3.Row
        self.db.execute('CREATE TABLE agent_install(id INTEGER PRIMARY KEY)'); self.db.execute('INSERT INTO agent_install VALUES(1)')
        journal.migrate(self.db)
        self.volumes={}
        for name in ('synthetic_bot','synthetic_agent'):
            path=tmp_path/name;path.mkdir(mode=0o700);self.volumes[name]=path
        if legacy:
            with sqlite3.connect(self.volumes['synthetic_agent']/'agent.db') as db:db.executescript(SCHEMA)
            (self.volumes['synthetic_agent']/'agent.key').write_bytes(b'synthetic-key')
        self.retained = None
        if legacy:
            self.retained={'manifest_version':1,'compose':{'services':{'ava_bot':{'image':'sha256:'+'a'*64},
                'ava_agent':{'image':'sha256:'+'c'*64,'volumes':[{'type':'volume','source':'agent_private','target':'/var/lib/ava-agent'}]}},'volumes':{'agent_private':{'name':'synthetic_agent'}},'networks':{}}}
            (tmp_path/'.ava-rollback-ag2.json').write_text(json.dumps(self.retained))
    def containers(self, service):return self.rows[service]
    def legacy_volume_exists(self):return self.legacy
    def core(self, request):
        action=request['action']; self.events.append('core:'+action)
        if self.failure=='journal' and action=='begin':raise RuntimeError('journal refused')
        values={k:v for k,v in request.items() if k!='action'}
        if action in ('snapshot','recover-drain'):
            if action=='recover-drain':journal.recover_draining(self.db)
            return self.facts|{'agent':self.facts['agent']|dict(self.db.execute('SELECT draining,draining_operation_id FROM agent_install').fetchone()),'latest':journal.latest(self.db),'completed':journal.latest(self.db,completed=True)}
        if action=='begin':return journal.begin(self.db,**values)
        if action=='intent':
            self.db.execute('UPDATE optional_migrations SET intent_json=? WHERE id=?',(json.dumps(values['intent']),values['id']));return journal.get(self.db,values['id'])
        if action=='bind':return journal.bind_manifest(self.db,values['id'],values['digest'])
        if action=='publishing':return journal.publishing(self.db,values['id'],values.get('displaced_path'))
        if action=='complete':return journal.complete(self.db,values['id'],values['marker'])
        if action=='removed':
            return journal.removed(self.db,values['id'])
        if action=='removal-phase':
            return journal.removal_phase(self.db,values['id'],values['phase'],values.get('receipt'))
        if action in ('removal-prepare','removal-purge','removal-erased','returned'):
            if self.failure==action:raise RuntimeError('synthetic '+action+' failure')
            return None
        if action=='fail':return journal.fail(self.db,values['id'])
        if action=='drain':journal.set_draining(self.db,values['id']);return None
        if action=='clear-drain':journal.clear_draining(self.db,values['id']);return None
        if action=='readiness':
            if self.failure=='ready':return {'state':3}
            from services.agent_readiness import package_state
            return {'state':package_state(values['intent'],channels_seen=self.facts['bot']['last_seen_at'],
                agent=self.facts['agent'],after_generation=values['after_generation'],started_at=values['started_at'])}
        raise AssertionError(action)
    def quiesce_workers(self):self.events.append('quiesce-workers')
    def _image(self):return self.image
    def build(self):
        self.events.append('build')
        if self.failure=='build':raise RuntimeError('build failed')
        return self.image
    def prepare(self, back_volume=None):
        self.events.append('prepare')
        if back_volume and back_volume not in self.volumes:
            path=self.root/back_volume;path.mkdir(mode=0o700);self.volumes[back_volume]=path
    def worker(self, request, *, source_volume=None, back_volume=None):
        action=request['action'];self.events.append('worker:'+action)
        if self.failure=='back-copy' and action=='stage' and back_volume:raise RuntimeError('synthetic back copy failure')
        if self.failure=='receipt-once' and action=='receipt' and request.get('completed'):
            self.failure=None;raise RuntimeError('synthetic receipt failure')
        if self.failure=='forward-stage-once' and action=='stage' and source_volume and not back_volume:
            self.failure=None;raise RuntimeError('synthetic forward stage failure')
        root=self.volumes[back_volume or 'synthetic_bot']
        worker=VolumeTransaction(root,owner=(os.getuid(),os.getgid()),live_name='state' if back_volume else 'harness')
        op=request.get('operation')
        if action=='invalidate':worker.invalidate_receipt();return None
        if action=='removal':
            self.removal=request['value'];return None
        if action=='removal-ack':return {'operation_id':self.removal['operation_id'],'chats_notified':0}
        if action=='reinstall':
            from ava_bot.lifecycle import Lifecycle
            self.reinstall=request;Lifecycle(root).mark_returned(request['returned_from']);return None
        if action=='erase-finish':
            from ava_bot.erase import finish
            finish(root,request['operation_id']);return None
        if action=='stage':
            source=self.volumes[source_volume] if source_volume else None
            if request.get('source')=='/var/lib/ava-bot/harness':source=self.volumes['synthetic_bot']/'harness'
            return {'digest':worker.stage(source,retained=request.get('retained') is True)}
        if action=='seal':worker.seal(op,request['intent']);return None
        if action=='publish':
            if back_volume:worker.publish_back(op,publishing=lambda path:None);return worker.read_marker(root,op)
            worker.publish(op,publishing=lambda path:None);return worker.read_marker(worker.live,op)
        if action=='recover':
            result=worker.recover_back(op) if back_volume else worker.recover(op)
            return {'outcome':result,'marker':worker.read_marker(root if back_volume else worker.live,op) if result=='complete' else None}
        if action=='receipt':return worker.reconcile_receipt(request['latest'],request['completed'])
        if action=='intent':
            (worker.live/'.intent.json').write_text(json.dumps(request['intent']));return None
        if action=='cleanup':return None
        raise AssertionError(action)
    def stop(self, service):
        self.events.append('stop:'+service)
        for row in self.rows[service]:row['State']['Running']=False
    def start(self, compose, *, restore=False):
        self.events.append('restore:'+','.join(sorted(compose['services'])) if restore else 'start:ava_bot')
        if restore:self.restored_compose=compose
        if self.failure=='start' and not restore:raise RuntimeError('start failed')
        self.facts['agent']['generation']+=1
        self.facts['agent']['last_seen_at']=time.time()
        self.facts['bot']['last_seen_at']=time.time()
        for name in compose['services']:
            self.rows[name]=[{'Id':name+'-id','Image':compose['services'][name]['image'],'State':{'Running':True}}]
    def sleep(self, seconds):pass
    def erase(self,operation_id):
        from ava_bot.erase import erase
        self.events.append('erase')
        if self.failure=='erase':raise RuntimeError('synthetic erase failure')
        return erase(list(self.volumes.values()),operation_id)


def test_manifestless_legacy_refusal_is_idempotent_and_does_not_mutate(tmp_path):
    backend=Backend(tmp_path,legacy=True);(tmp_path/'.ava-rollback-ag2.json').unlink()
    installer=optional_install.Installer(backend)
    for _ in range(2):
        with pytest.raises(optional_install.Refused):installer.run()
    assert all(event=='core:snapshot' for event in backend.events)
    assert journal.latest(backend.db) is None


def test_fresh_and_bot_only_bypass_legacy_manifest_and_initialize_once(tmp_path):
    backend=Backend(tmp_path,installed=False)
    (tmp_path/'.ava-rollback-ag2.json').write_text('not consulted')
    installer=optional_install.Installer(backend)
    installer.run()
    row=journal.latest(backend.db)
    assert row['kind']=='initialize' and row['state']=='completed'
    assert json.loads((backend.volumes['synthetic_bot']/'harness/.intent.json').read_text())['agent']['installed'] is False
    installer.run()
    assert journal.latest(backend.db)['id']==row['id']
    installer.run(enable_harness=True)
    assert journal.latest(backend.db)['id']==row['id']
    assert json.loads((backend.volumes['synthetic_bot']/'harness/.intent.json').read_text())['agent']['installed'] is True
    installer.run()
    assert json.loads((backend.volumes['synthetic_bot']/'harness/.intent.json').read_text())['agent']['installed'] is True


def test_build_precedes_stop_and_receipt_invalidation_is_first_after_started(tmp_path):
    backend=Backend(tmp_path,legacy=True)
    optional_install.Installer(backend).run()
    assert backend.events.index('build')<backend.events.index('stop:ava_agent')
    begin=backend.events.index('core:begin')
    assert backend.events[begin+1]=='worker:invalidate'
    assert backend.events.index('core:bind')<backend.events.index('worker:seal')
    assert backend.events.index('core:publishing')<backend.events.index('worker:publish')
    complete=backend.events.index('core:complete')
    assert 'worker:receipt' in backend.events[complete+1:]


@pytest.mark.parametrize('phase',['build','journal'])
def test_pre_stop_failures_keep_preceding_services_running(tmp_path,phase):
    backend=Backend(tmp_path,legacy=True);backend.failure=phase
    with pytest.raises(RuntimeError):optional_install.Installer(backend).run()
    assert not any(event.startswith(('stop:','start:','restore:')) for event in backend.events)


def test_rollback_then_forward_uses_current_fresh_legacy_source(tmp_path):
    backend=Backend(tmp_path,legacy=True);installer=optional_install.Installer(backend)
    installer.run()
    installer.run(back=True)
    back=journal.latest(backend.db)
    assert back['direction']=='back' and back['authoritative'].startswith('legacy:')
    fresh=backend.volumes[back['authoritative'].split(':',1)[1]]
    with sqlite3.connect(fresh/'agent.db') as db:
        db.execute("INSERT INTO turn_state VALUES('after-back','investigation','accepted',1,'{}')")
    installer.run()
    with sqlite3.connect(backend.volumes['synthetic_bot']/'harness/agent.db') as db:
        assert db.execute("SELECT 1 FROM turn_state WHERE turn_id='after-back'").fetchone()
    assert not (backend.volumes['synthetic_agent']/'harness').exists()


def test_repair_disabled_harness_never_restarts_package(tmp_path):
    backend=Backend(tmp_path,legacy=True,enabled='false');installer=optional_install.Installer(backend)
    installer.run();backend.events.clear()
    installer.run(repair=True)
    assert 'start:ava_bot' not in backend.events and 'build' not in backend.events


def test_failed_package_start_copies_back_before_exact_running_matrix_restore(tmp_path):
    backend=Backend(tmp_path,legacy=True)
    backend.rows['ava_bot'][0]['State']['Running']=False
    backend.failure='start'
    with pytest.raises(RuntimeError):optional_install.Installer(backend).run()
    assert 'restore:ava_agent' in backend.events
    assert 'restore:ava_agent,ava_bot' not in backend.events
    rows=backend.db.execute('SELECT direction,state,authoritative FROM optional_migrations ORDER BY epoch').fetchall()
    assert [row['state'] for row in rows]==['completed','completed','failed']
    assert rows[1]['direction']=='back' and rows[1]['authoritative'].startswith('legacy:')
    assert not (backend.volumes['synthetic_bot']/'harness.ready.json').exists()
    assert backend.db.execute('SELECT draining FROM agent_install').fetchone()[0]==0


def test_enabled_repair_reconciles_receipt_before_restart_without_new_epoch(tmp_path):
    backend=Backend(tmp_path,legacy=True);installer=optional_install.Installer(backend)
    installer.run();first=journal.latest(backend.db)
    (backend.volumes['synthetic_bot']/'harness.ready.json').unlink()
    backend.events.clear();installer.run(repair=True)
    assert journal.latest(backend.db)['id']==first['id']
    assert backend.events.index('worker:receipt')<backend.events.index('start:ava_bot')
    assert 'build' not in backend.events


def test_failed_back_copy_restores_package_receipt_and_releases_only_owned_drain(tmp_path):
    backend=Backend(tmp_path,legacy=True);installer=optional_install.Installer(backend)
    installer.run();backend.failure='back-copy';backend.events.clear()
    with pytest.raises(RuntimeError):installer.run(back=True)
    assert 'restore:ava_bot' in backend.events
    assert journal.latest(backend.db)['state']=='failed'
    assert (backend.volumes['synthetic_bot']/'harness.ready.json').is_file()
    assert backend.db.execute('SELECT draining FROM agent_install').fetchone()[0]==0


def test_repeated_back_does_not_overwrite_new_legacy_state(tmp_path):
    backend=Backend(tmp_path,legacy=True);installer=optional_install.Installer(backend)
    installer.run();installer.run(back=True)
    first=journal.latest(backend.db)
    backend.events.clear();installer.run(back=True)
    assert journal.latest(backend.db)['id']==first['id']
    assert 'worker:stage' not in backend.events


def restored_agent_volume(backend):
    compose=backend.restored_compose
    mount=next(item for item in compose['services']['ava_agent']['volumes'] if item['target']=='/var/lib/ava-agent')
    return compose['volumes'].get(mount['source'],{}).get('name','synthetic_agent')


def put_turn(path,turn):
    with sqlite3.connect(path/'agent.db') as db:
        db.execute('INSERT INTO turn_state VALUES(?,?,\'awaiting\',1,\'{}\')',(turn,'investigation'))


def test_receipt_failure_after_forward_completion_restores_matching_authority_and_preserves_retry(tmp_path):
    backend=Backend(tmp_path,legacy=True);backend.failure='receipt-once'
    with pytest.raises(RuntimeError):optional_install.Installer(backend).run()
    current=journal.latest(backend.db)
    assert current['authoritative'].startswith('legacy:')
    volume=restored_agent_volume(backend)
    assert current['authoritative']=='legacy:'+volume
    put_turn(backend.volumes[volume],'legacy-after-receipt-failure')
    optional_install.Installer(backend).run()
    with sqlite3.connect(backend.volumes['synthetic_bot']/'harness/agent.db') as db:
        assert db.execute("SELECT 1 FROM turn_state WHERE turn_id='legacy-after-receipt-failure'").fetchone()


def test_failed_forward_after_back_restores_authoritative_fresh_volume_not_original(tmp_path):
    backend=Backend(tmp_path,legacy=True);optional_install.Installer(backend).run()
    optional_install.Installer(backend).run(back=True)
    volume=journal.latest(backend.db)['authoritative'].split(':',1)[1]
    put_turn(backend.volumes[volume],'legacy-after-back')
    backend.failure='forward-stage-once'
    with pytest.raises(RuntimeError):optional_install.Installer(backend).run()
    assert restored_agent_volume(backend)==volume
    put_turn(backend.volumes[restored_agent_volume(backend)],'legacy-after-failed-forward')
    optional_install.Installer(backend).run()
    with sqlite3.connect(backend.volumes['synthetic_bot']/'harness/agent.db') as db:
        assert db.execute("SELECT count(*) FROM turn_state WHERE turn_id IN ('legacy-after-back','legacy-after-failed-forward')").fetchone()[0]==2


def test_initial_legacy_source_comes_from_retained_compose_when_new_config_prunes_it(tmp_path):
    backend=Backend(tmp_path,legacy=True)
    del backend.config['volumes']['agent_private']
    optional_install.Installer(backend).run()
    assert journal.latest(backend.db)['source']=='legacy:synthetic_agent'


@pytest.mark.parametrize('crash',['after-displacement','after-publication','bound-invalid-stage','older-live-valid-stage'])
def test_interrupted_coordinator_recovers_without_reidentifying_operation(tmp_path,crash):
    backend=Backend(tmp_path,legacy=True)
    optional_install.Installer(backend).run();optional_install.Installer(backend).run(back=True)
    previous=journal.latest(backend.db);volume=previous['authoritative'].split(':',1)[1]
    put_turn(backend.volumes[volume],'post-back-before-crash')
    intent=json.loads(previous['intent_json'])
    op=journal.begin(backend.db,kind='migrate',direction='forward',source=previous['authoritative'],
        destination='/var/lib/ava-bot/harness',install_id='synthetic-install',authoritative=previous['authoritative'],
        manifest_sha256=None,intent=intent)
    worker=VolumeTransaction(backend.volumes['synthetic_bot'],owner=(os.getuid(),os.getgid()))
    worker.invalidate_receipt();digest=worker.stage(backend.volumes[volume])
    op=journal.bind_manifest(backend.db,op['id'],digest)
    worker.seal(op,intent)
    if crash=='bound-invalid-stage':
        (worker.staging/'agent.key').write_bytes(b'corrupted')
    else:
        op=journal.publishing(backend.db,op['id'],str(worker.displaced(op)))
        if crash!='older-live-valid-stage':
            def interruption(event):
                if event==('displace_parent_fsynced' if crash=='after-displacement' else 'publish_parent_fsynced'):
                    raise InterruptedError('simulated process loss')
            worker.boundary=interruption
            with pytest.raises(InterruptedError):worker.publish(op,publishing=lambda path:None)
    optional_install.Installer(backend).run()
    recovered=journal.get(backend.db,op['id'])
    assert recovered['id']==op['id'] and recovered['epoch']==op['epoch'] and recovered['manifest_sha256']==digest
    if crash in ('after-displacement','bound-invalid-stage'):
        assert recovered['state']=='failed' and journal.latest(backend.db)['epoch']==op['epoch']+1
    else:
        assert recovered['state']=='completed' and journal.latest(backend.db)['id']==op['id']
    with sqlite3.connect(worker.live/'agent.db') as db:
        assert db.execute("SELECT 1 FROM turn_state WHERE turn_id='post-back-before-crash'").fetchone()
    receipt=json.loads(worker.receipt.read_text())
    assert receipt['operation_id']==journal.latest(backend.db)['id']


def test_abandoned_workers_are_quiesced_before_new_mutation(tmp_path):
    backend=Backend(tmp_path,legacy=True)
    optional_install.Installer(backend).run()
    index=backend.events.index('quiesce-workers')
    assert index<backend.events.index('build')<backend.events.index('prepare')
    assert index<backend.events.index('core:begin')


def test_worker_recovery_checks_exact_owner_project_role_and_running_state(tmp_path):
    runtime=object.__new__(optional_install.Runtime);runtime.project='synthetic';runtime.docker='docker'
    calls=[]
    labels={'com.ava.optional.project':'synthetic','com.ava.optional.owner':'installer-v1','com.ava.optional.role':'worker'}
    def row(identifier,changes=None,running=True):
        return {'Id':identifier,'Config':{'Labels':labels|(changes or {})},'State':{'Running':running}}
    def run(args,payload=None,**kwargs):
        calls.append(args)
        if args[1]=='ps':return 'worker prepare unrelated other-project ordinary stopped'
        if args[1]=='inspect':return [row('worker'),row('prepare',{'com.ava.optional.role':'prepare'}),
            row('unrelated',{'com.ava.optional.role':'application'}),row('other-project',{'com.ava.optional.project':'other'}),
            row('ordinary',{'com.ava.optional.owner':'compose'}),row('stopped',running=False)]
        return ''
    runtime._run=run
    runtime.quiesce_workers()
    assert calls[-1]==['docker','stop','--time','15','worker','prepare']
    assert 'label=com.ava.optional.owner=installer-v1' in calls[0]
    assert 'label=com.ava.optional.project=synthetic' in calls[0]


def test_worker_quiescence_failure_aborts_before_new_mutation(tmp_path):
    backend=Backend(tmp_path,legacy=True)
    def refuse():raise RuntimeError('worker still active')
    backend.quiesce_workers=refuse
    with pytest.raises(RuntimeError):optional_install.Installer(backend).run()
    assert backend.events==['core:snapshot']


def test_failure_compensation_keeps_drain_owned_until_restored_target_ready(tmp_path):
    backend=Backend(tmp_path,legacy=True);backend.failure='start'
    with pytest.raises(RuntimeError):optional_install.Installer(backend).run()
    restore=backend.events.index('restore:ava_agent,ava_bot')
    assert all(index>restore for index,event in enumerate(backend.events) if event=='core:clear-drain')


def test_missing_manifest_refuses_from_legacy_labels_even_when_old_core_has_no_new_helper(tmp_path):
    backend=Backend(tmp_path,legacy=True);(tmp_path/'.ava-rollback-ag2.json').unlink()
    backend.core=lambda request: (_ for _ in ()).throw(RuntimeError('old Core has no journal helper'))
    with pytest.raises(optional_install.Refused):optional_install.Installer(backend).run()


@pytest.mark.parametrize('disabled',[False,True])
def test_tools_off_migration_and_back_use_health_not_admission_policy(tmp_path,monkeypatch,disabled):
    monkeypatch.setenv('AAVA_AGENT_READY_TIMEOUT','0')
    backend=Backend(tmp_path,legacy=True,enabled='false' if disabled else 'true')
    backend.facts['tools_enabled']=False;backend.facts['available']=False
    optional_install.Installer(backend).run()
    optional_install.Installer(backend).run(back=True)
    assert journal.latest(backend.db)['state']=='completed'
    assert backend.facts['tools_enabled'] is False
    assert backend.db.execute('SELECT draining FROM agent_install').fetchone()[0]==0
    assert not any('check_available' in event for event in backend.events)


@pytest.mark.parametrize('labelled_physical_volume',[False,True])
def test_legacy_volume_detection_uses_exact_labels_not_declaration_or_name(labelled_physical_volume):
    runtime=object.__new__(optional_install.Runtime);runtime.project='synthetic';runtime.docker='docker'
    runtime.config={'volumes':{'agent_private':{'name':'synthetic_agent_private'}}}
    calls=[]
    def run(args,*a,**k):
        calls.append(args)
        return 'synthetic_agent_private' if labelled_physical_volume else ''
    runtime._run=run
    assert runtime.legacy_volume_exists() is labelled_physical_volume
    assert calls==[['docker','volume','ls','-q','--filter','label=com.docker.compose.project=synthetic',
                   '--filter','label=com.docker.compose.volume=agent_private']]


def test_completed_back_reentry_restores_target_after_crash_before_old_service_start(tmp_path):
    backend=Backend(tmp_path,legacy=True)
    optional_install.Installer(backend).run();optional_install.Installer(backend).run(back=True)
    completed=journal.latest(backend.db)
    for rows in backend.rows.values():
        for row in rows:row['State']['Running']=False
    backend.events.clear()
    optional_install.Installer(backend).run(back=True)
    assert 'restore:ava_agent,ava_bot' in backend.events
    assert restored_agent_volume(backend)==completed['authoritative'].split(':',1)[1]
    assert journal.latest(backend.db)['id']==completed['id'] and 'worker:stage' not in backend.events


@pytest.mark.parametrize('after_back',[False,True])
@pytest.mark.parametrize('target,read_only',[
    ('/var/lib/ava-agent/agent.db',False),('/var/lib/ava-agent/agent.db',True),
    ('/var/lib/ava-agent/./keys',False),('/var/lib/ava-agent/a/../agent.db',False),
    ('/var/lib/ava-agent/',False),('/var/lib/ava-agent/.',False)])
def test_legacy_nested_or_duplicate_mount_refusal_is_read_only_before_mutation(tmp_path,target,read_only,after_back):
    import hashlib
    backend=Backend(tmp_path,legacy=True)
    if after_back:
        optional_install.Installer(backend).run();optional_install.Installer(backend).run(back=True)
        backend.events.clear()
    previous=journal.latest(backend.db)
    manifest=json.loads((tmp_path/'.ava-rollback-ag2.json').read_text())
    manifest['compose']['services']['ava_agent']['volumes'].append(
        {'type':'bind','source':'/synthetic/external-state','target':target,'read_only':read_only})
    (tmp_path/'.ava-rollback-ag2.json').write_text(json.dumps(manifest))
    source=backend.volumes[previous['authoritative'].split(':',1)[1] if after_back else 'synthetic_agent']
    before={path.name:(hashlib.sha256(path.read_bytes()).hexdigest(),path.stat().st_uid,path.stat().st_mode)
            for path in source.iterdir() if path.is_file()}
    with pytest.raises(RuntimeError,match='unsupported mount layout'):optional_install.Installer(backend).run()
    assert backend.events==['core:snapshot'] and journal.latest(backend.db)==previous
    assert all(row['State']['Running'] for rows in backend.rows.values() for row in rows)
    after={path.name:(hashlib.sha256(path.read_bytes()).hexdigest(),path.stat().st_uid,path.stat().st_mode)
           for path in source.iterdir() if path.is_file()}
    assert after==before


def test_literal_legacy_root_allows_sibling_mount_through_back_and_reentry(tmp_path):
    backend=Backend(tmp_path,legacy=True)
    manifest=json.loads((tmp_path/'.ava-rollback-ag2.json').read_text())
    mounts=manifest['compose']['services']['ava_agent']['volumes']
    mounts.append({'type':'bind','source':'/synthetic/unrelated','target':'/var/lib/ava-agent-other'})
    (tmp_path/'.ava-rollback-ag2.json').write_text(json.dumps(manifest))
    optional_install.Installer(backend).run()
    optional_install.Installer(backend).run(back=True)
    committed=journal.latest(backend.db)
    optional_install.Installer(backend).run(back=True)
    assert journal.latest(backend.db)['id']==committed['id'] and committed['state']=='completed'


@pytest.mark.parametrize('alias',['/var/lib/ava-agent/.','/var/lib/ava-agent/','/var/lib/./ava-agent'])
def test_nonliteral_legacy_root_alias_refused_before_mutation(tmp_path,alias):
    backend=Backend(tmp_path,legacy=True)
    path=tmp_path/'.ava-rollback-ag2.json';manifest=json.loads(path.read_text())
    manifest['compose']['services']['ava_agent']['volumes'][0]['target']=alias
    path.write_text(json.dumps(manifest))
    with pytest.raises(RuntimeError,match='unsupported mount layout'):
        optional_install.Installer(backend).run()
    assert backend.events==['core:snapshot'] and journal.latest(backend.db) is None
    assert all(row['State']['Running'] for rows in backend.rows.values() for row in rows)


def test_remove_keep_retains_identity_data_and_reinstall_reboots_with_fresh_receipt(tmp_path):
    backend=Backend(tmp_path,installed=False)
    optional_install.Installer(backend).run(enable_harness=True)
    live=backend.volumes['synthetic_bot']/'harness'
    (live/'keys/retained.key').write_text('synthetic-retained-key')
    before=dict(backend.facts['bot']);generation=backend.facts['agent']['generation']
    backend.events=[]
    optional_install.Installer(backend).run(remove=True)
    removal=journal.latest(backend.db)
    assert removal['authoritative']=='removed:kept'
    assert backend.facts['bot']==before
    assert (live/'keys/retained.key').read_text()=='synthetic-retained-key'
    assert not (live.parent/'harness.ready.json').exists()
    assert not backend.rows['ava_bot'][0]['State']['Running']
    assert 'build' not in backend.events and 'worker:stage' not in backend.events
    assert backend.events.index('worker:invalidate')<backend.events.index('core:drain')<backend.events.index('stop:ava_bot')
    optional_install.Installer(backend).reconcile()
    assert not (live.parent/'harness.ready.json').exists()
    optional_install.Installer(backend).run(remove=True)
    assert journal.latest(backend.db)['id']==removal['id']
    optional_install.Installer(backend).run()
    assert (live/'keys/retained.key').read_text()=='synthetic-retained-key'
    assert backend.facts['agent']['generation']>generation
    assert (live.parent/'harness.ready.json').exists()
    assert 'core:returned' in backend.events


@pytest.mark.parametrize('phase',['removal-prepare','erase','removal-erased'])
def test_erase_failure_resumes_same_journal_and_purge_precedes_delete(tmp_path,phase):
    backend=Backend(tmp_path,installed=False)
    optional_install.Installer(backend).run(enable_harness=True)
    backend.failure=phase;backend.events=[]
    with pytest.raises(RuntimeError):optional_install.Installer(backend).run(remove=True,erase=True)
    operation=journal.latest(backend.db)
    assert operation['state']=='started'
    assert backend.db.execute('SELECT draining FROM agent_install').fetchone()[0]==1
    if phase=='removal-prepare':
        assert 'stop:ava_bot' not in backend.events and 'erase' not in backend.events
    backend.failure=None
    optional_install.Installer(backend).run(remove=True,erase=True)
    assert journal.latest(backend.db)['id']==operation['id']
    assert journal.latest(backend.db)['authoritative']=='removed:erased'
    assert backend.events.index('core:removal-purge')<backend.events.index('erase')
    assert backend.db.execute('SELECT draining FROM agent_install').fetchone()[0]==0
    assert not list(backend.volumes['synthetic_bot'].iterdir())
    optional_install.Installer(backend).run()
    assert journal.latest(backend.db)['kind']=='initialize'


@pytest.mark.parametrize('mode',['repair','back'])
def test_removed_package_requires_explicit_install_not_repair_or_back(tmp_path,mode):
    backend=Backend(tmp_path,installed=False)
    optional_install.Installer(backend).run(enable_harness=True)
    optional_install.Installer(backend).run(remove=True)
    backend.events=[]
    with pytest.raises(optional_install.Refused):optional_install.Installer(backend).run(**{mode:True})
    assert 'start:ava_bot' not in backend.events and 'worker:receipt' not in backend.events


@pytest.mark.parametrize('erase',[False,True])
@pytest.mark.parametrize('boundary',['core:begin','worker:invalidate','worker:removal','core:drain',
    'core:removal-prepare','stop:ava_bot','core:removed','core:clear-drain'])
def test_removal_process_death_after_each_boundary_resumes_same_operation(tmp_path,erase,boundary):
    class Death(BaseException):pass
    backend=Backend(tmp_path,installed=False)
    optional_install.Installer(backend).run(enable_harness=True)
    originals={name:getattr(backend,name) for name in ('core','worker','stop')}
    fired=[]
    def wrap(name):
        def call(*args,**kwargs):
            result=originals[name](*args,**kwargs)
            event=name+':'+(args[0]['action'] if name in ('core','worker') else args[0])
            if event==boundary and not fired:
                fired.append(True);raise Death()
            return result
        return call
    for name in originals:setattr(backend,name,wrap(name))
    with pytest.raises(Death):optional_install.Installer(backend).run(remove=True,erase=erase)
    operation=journal.latest(backend.db)
    optional_install.Installer(backend).run(remove=True,erase=erase)
    assert journal.latest(backend.db)['id']==operation['id']
    assert journal.latest(backend.db)['state']=='completed'
    assert backend.db.execute('SELECT draining FROM agent_install').fetchone()[0]==0
    assert not backend.rows['ava_bot'][0]['State']['Running']


def test_keep_then_offline_erase_does_not_start_package_or_request_live_purge(tmp_path):
    backend=Backend(tmp_path,installed=False)
    optional_install.Installer(backend).run(enable_harness=True)
    optional_install.Installer(backend).run(remove=True)
    backend.events=[]
    optional_install.Installer(backend).run(remove=True,erase=True)
    assert 'core:removal-purge' not in backend.events and 'start:ava_bot' not in backend.events
    operation=journal.latest(backend.db)
    assert operation['state']=='completed' and operation['removal_phase']=='completed'
    assert json.loads(operation['erase_receipt_json'])['operation_id']==operation['id']
    assert not list(backend.volumes['synthetic_bot'].iterdir())


def test_live_purge_timeout_falls_back_only_after_verified_stop(tmp_path,monkeypatch):
    monkeypatch.setenv('AAVA_AGENT_DRAIN_TIMEOUT','0')
    backend=Backend(tmp_path,installed=False)
    optional_install.Installer(backend).run(enable_harness=True)
    backend.failure='removal-purge';backend.events=[]
    optional_install.Installer(backend).run(remove=True,erase=True)
    assert backend.events.index('core:removal-purge')<backend.events.index('stop:ava_bot')<backend.events.index('erase')
    assert journal.latest(backend.db)['authoritative']=='removed:erased'


def test_still_running_package_refuses_offline_deletion(tmp_path,monkeypatch):
    backend=Backend(tmp_path,installed=False)
    optional_install.Installer(backend).run(enable_harness=True)
    monkeypatch.setattr(backend,'stop',lambda name:None)
    with pytest.raises(RuntimeError,match='still running'):optional_install.Installer(backend).run(remove=True,erase=True)
    assert 'erase' not in backend.events
    assert journal.latest(backend.db)['removal_phase']=='notified'


@pytest.mark.parametrize('extra',[{'type':'bind','source':'/tmp/synthetic','target':'/var/lib/ava-bot/harness'},
    {'type':'volume','source':'admin_state','target':'/var/lib/ava-bot'},
    {'type':'volume','source':'bot_private','target':'/var/lib/ava-bot/.'}])
def test_erase_mount_layout_refuses_nested_shared_or_aliased_state(extra):
    mounts=[{'type':'volume','source':logical,'target':target} for logical,target in
        (('bot_private','/var/lib/ava-bot'),('bot_public','/run/ava-chat-public'),('agent_public','/run/ava-agent-public'))]
    mounts=[m for m in mounts if m['target']!=extra['target']]+[extra]
    with pytest.raises(optional_install.UnsafeLayout):optional_install.erase_layout({'services':{'ava_bot':{'volumes':mounts}}})


def test_new_remove_missing_store_refuses_before_journal_mount_or_image(tmp_path,monkeypatch):
    backend=Backend(tmp_path,installed=False);before=dict(backend.facts['bot'])
    def refuse(*,erase):raise RuntimeError('optional state is absent')
    monkeypatch.setattr(backend,'validate_remove',refuse,raising=False)
    with pytest.raises(RuntimeError,match='state is absent'):optional_install.Installer(backend).run(remove=True,erase=True)
    assert journal.latest(backend.db) is None and backend.facts['bot']==before
    assert backend.events==['core:snapshot']


def test_missing_physical_volumes_preflight_is_read_only_and_never_prepares_roots():
    runtime=optional_install.Runtime.__new__(optional_install.Runtime)
    runtime.project='synthetic';runtime.docker='docker';events=[]
    runtime.config={'services':{'ava_bot':{'volumes':[{'type':'volume','source':logical,'target':target} for logical,target in
        (('bot_private','/var/lib/ava-bot'),('bot_public','/run/ava-chat-public'),('agent_public','/run/ava-agent-public'))]}},
        'volumes':{name:{'name':'synthetic_'+name} for name in ('bot_private','bot_public','agent_public')}}
    runtime._run=lambda argv:events.append(argv) or ''
    with pytest.raises(RuntimeError,match='Install or repair'):runtime.validate_remove(erase=True)
    assert events==[['docker','volume','ls','-q']]


def test_resuming_verified_deleted_operation_bypasses_new_request_preflight(tmp_path,monkeypatch):
    class Death(BaseException):pass
    backend=Backend(tmp_path,installed=False)
    optional_install.Installer(backend).run(enable_harness=True)
    original=backend.core
    def crash_after_deleted(request):
        result=original(request)
        if request['action']=='removal-phase' and request['phase']=='deleted':raise Death()
        return result
    backend.core=crash_after_deleted
    with pytest.raises(Death):optional_install.Installer(backend).run(remove=True,erase=True)
    operation=journal.latest(backend.db)
    assert operation['removal_phase']=='deleted' and operation['erase_receipt_json']
    backend.core=original
    def refuse(*,erase):raise AssertionError('new-operation preflight ran during recovery')
    monkeypatch.setattr(backend,'validate_remove',refuse,raising=False)
    optional_install.Installer(backend).run(remove=True,erase=True)
    assert journal.latest(backend.db)['id']==operation['id']
    assert journal.latest(backend.db)['state']=='completed'
    assert not list(backend.volumes['synthetic_bot'].iterdir())


def test_new_removal_missing_local_worker_image_has_no_journal_drain_or_mount_effect(tmp_path):
    backend=Backend(tmp_path,installed=False);before=dict(backend.facts['bot'])
    runtime=optional_install.Runtime.__new__(optional_install.Runtime)
    runtime.root=tmp_path;runtime.project='synthetic';runtime.docker='docker';runtime.image=None
    runtime.config={'services':{'ava_bot':{'image':'synthetic-package:source','volumes':[
        {'type':'volume','source':logical,'target':target} for logical,target in
        (('bot_private','/var/lib/ava-bot'),('bot_public','/run/ava-chat-public'),('agent_public','/run/ava-agent-public'))]}},
        'volumes':{name:{'name':'synthetic_'+name} for name in ('bot_private','bot_public','agent_public')}}
    commands=[]
    def run(argv,**kwargs):
        commands.append(argv)
        if argv[1:3]==['volume','ls']:return 'synthetic_bot_private synthetic_bot_public synthetic_agent_public'
        if argv[1:3]==['image','inspect']:raise RuntimeError('synthetic missing local image')
        raise AssertionError('preflight attempted a mutation')
    runtime._run=run;runtime.core=backend.core;runtime.quiesce_workers=backend.quiesce_workers
    with pytest.raises(RuntimeError,match='Build or update'):
        optional_install.Installer(runtime).run(remove=True,erase=True)
    assert backend.events==['core:snapshot']
    assert journal.latest(backend.db) is None and backend.facts['bot']==before
    assert commands and commands[-1][1:3]==['image','inspect']


def capability_runtime(tmp_path,*,caps='current',declared_volumes=None):
    from ava_bot.migration import removal_capabilities
    backend=Backend(tmp_path,installed=False)
    runtime=optional_install.Runtime.__new__(optional_install.Runtime)
    runtime.root=tmp_path;runtime.project='synthetic';runtime.docker='docker';runtime.image=None
    runtime.config={'services':{'ava_bot':{'image':'synthetic-package:source','volumes':[
        {'type':'volume','source':logical,'target':target} for logical,target in
        (('bot_private','/var/lib/ava-bot'),('bot_public','/run/ava-chat-public'),('agent_public','/run/ava-agent-public'))]}},
        'volumes':{name:{'name':'synthetic_'+name} for name in ('bot_private','bot_public','agent_public')}}
    commands=[];tag_image=['sha256:'+'a'*64]
    def run(argv,*args,json_result=False,**kwargs):
        commands.append(argv)
        if argv[1:3]==['volume','ls']:return 'synthetic_bot_private synthetic_bot_public synthetic_agent_public'
        if argv[1:3]==['image','inspect']:
            return declared_volumes if '.Config.Volumes' in ' '.join(argv) else tag_image[0]
        if argv[1]=='run' and '--mount' in argv:return None
        raise AssertionError('unexpected command')
    def bounded(argv,**kwargs):
        commands.append(argv)
        if argv[1]=='ps':return ''
        if caps=='old':raise RuntimeError('old package has no capability entry point')
        if caps=='missing':return ''
        if caps=='malformed':return json.dumps(removal_capabilities()|{'version':True})
        return json.dumps(removal_capabilities())
    runtime._run=run;runtime._bounded=bounded;runtime.core=backend.core;runtime.quiesce_workers=backend.quiesce_workers
    return runtime,backend,commands,tag_image


@pytest.mark.parametrize('caps',['old','missing','malformed'])
def test_unsupported_worker_capabilities_refuse_before_new_remove_journal(tmp_path,caps):
    runtime,backend,commands,_=capability_runtime(tmp_path,caps=caps)
    with pytest.raises(RuntimeError,match='Build or update'):optional_install.Installer(runtime).run(remove=True,erase=True)
    assert backend.events==['core:snapshot'] and journal.latest(backend.db) is None
    assert not any('--mount' in argv for argv in commands)


def test_current_probe_is_isolated_readonly_and_pins_all_worker_uses_against_retag(tmp_path):
    runtime,_,commands,tag_image=capability_runtime(tmp_path)
    runtime.validate_remove(erase=False)
    probe=next(argv for argv in commands if argv[1]=='run')
    assert '--read-only' in probe and '--mount' not in probe and '--volume' not in probe
    assert all(probe[probe.index(option)+1]==value for option,value in [('--network','none'),('--user','1000:1000'),('--cap-drop','ALL'),('--pull','never')])
    assert 'sha256:'+'a'*64 in probe and 'VolumeTransaction(' not in probe[-1]
    tag_image[0]='sha256:'+'b'*64
    runtime.worker({'action':'invalidate'})
    worker=commands[-1]
    assert 'sha256:'+'a'*64 in worker and tag_image[0] not in worker
    assert worker[worker.index('--pull')+1]=='never'


@pytest.mark.parametrize('volumes',[{'/var/lib/ava-bot':{}},[],False,'invalid'])
def test_image_declared_state_volumes_refuse_without_starting_probe(tmp_path,volumes):
    runtime,backend,commands,_=capability_runtime(tmp_path,declared_volumes=volumes)
    with pytest.raises(RuntimeError,match='Build or update'):optional_install.Installer(runtime).run(remove=True,erase=True)
    assert backend.events==['core:snapshot'] and journal.latest(backend.db) is None
    assert not any(argv[1]=='run' for argv in commands)


@pytest.mark.parametrize('code,timeout,limit,message',[
    ('import time;time.sleep(60)',.1,4096,'timed out'),
    ('import sys;sys.stderr.write("sensitive"*1000)',5,128,'output is invalid'),
])
def test_capability_probe_bounds_time_and_both_streams_without_output_leak(tmp_path,code,timeout,limit,message):
    runtime=optional_install.Runtime.__new__(optional_install.Runtime);runtime.root=tmp_path
    with pytest.raises(RuntimeError,match=message) as error:
        runtime._bounded([sys.executable,'-c',code],timeout=timeout,limit=limit)
    assert 'sensitive' not in str(error.value)


def test_removal_restart_reuses_persisted_image_after_retag(tmp_path):
    class Death(BaseException):pass
    backend=Backend(tmp_path,installed=False)
    optional_install.Installer(backend).run(enable_harness=True)
    original=backend.core;worker=backend.worker;images=[]
    def crash(request):
        result=original(request)
        if request['action']=='removal-phase' and request['phase']=='stopped':raise Death()
        return result
    backend.core=crash
    with pytest.raises(Death):optional_install.Installer(backend).run(remove=True,erase=True)
    operation=journal.latest(backend.db)
    assert json.loads(operation['intent_json'])['removal_worker_image']=='sha256:'+'b'*64
    backend.image='sha256:'+'c'*64;backend.core=original
    def record(request,**kwargs):
        images.append(backend.image)
        return worker(request,**kwargs)
    backend.worker=record
    optional_install.Installer(backend).run(remove=True,erase=True)
    assert images and set(images)=={'sha256:'+'b'*64}
    assert journal.latest(backend.db)['state']=='completed'


@pytest.mark.parametrize('phase', ['started', 'notified', 'stopped', 'deleted'])
def test_removal_settles_late_cards_after_stop_on_every_recovery_phase(tmp_path, phase):
    backend = Backend(tmp_path, installed=False)
    optional_install.Installer(backend).run(enable_harness=True)
    original = backend.core
    class Death(BaseException):
        pass
    def interrupt(request):
        result = original(request)
        if request['action'] == 'removal-phase' and request['phase'] == phase:
            raise Death()
        return result
    if phase != 'started':
        backend.core = interrupt
        with pytest.raises(Death):
            optional_install.Installer(backend).run(remove=True, erase=True)
        backend.core = original
    backend.events = []
    optional_install.Installer(backend).run(remove=True, erase=True)
    stop = max(backend.events.index('stop:ava_bot'), backend.events.index('stop:ava_agent'))
    prepares = [i for i, event in enumerate(backend.events) if event == 'core:removal-prepare']
    assert prepares and max(prepares) > stop
    assert max(prepares) < backend.events.index('core:removed')
    if 'erase' in backend.events:
        assert max(prepares) < backend.events.index('erase')


@pytest.mark.parametrize('interrupted',[False,True])
def test_erase_finish_worker_never_copies_image_harness_into_erased_volume(tmp_path,interrupted):
    from ava_bot.erase import erase,finish
    runtime,backend,commands,_=capability_runtime(tmp_path)
    runtime.image='sha256:'+'a'*64
    root=backend.volumes['synthetic_bot']
    operation={'id':'a'*32,'kind':'remove_erase','state':'completed','authoritative':'removed:erased',
               'intent_json':json.dumps({'removal_worker_image':runtime.image})}
    erase([root],operation['id'])
    failures=[interrupted]
    original=runtime._run
    def run(argv,request=None,**kwargs):
        if request and request.get('action')=='erase-finish':
            commands.append(argv)
            mount=next(value for value in argv if value.startswith('type=volume,src=synthetic_bot_private,'))
            # Docker seeds an empty volume from the image unless this exact
            # mount opts out. No daemon is used by this filesystem model.
            if 'volume-nocopy' not in mount:
                (root/'harness').mkdir(exist_ok=True)
            if failures[0]:
                failures[0]=False
                raise RuntimeError('synthetic crash after journal completion, before cleanup')
            finish(root,operation['id'])
            return None
        return original(argv,request,**kwargs)
    runtime._run=run
    installer=optional_install.Installer(runtime)
    if interrupted:
        with pytest.raises(RuntimeError,match='synthetic crash'):
            installer.finish_erased(operation)
        assert (root/'erase.json').exists()
    installer.finish_erased(operation)
    installer.finish_erased(operation)
    assert not list(root.iterdir())
    workers=[argv for argv in commands if '-m' in argv and 'ava_bot.migration' in argv]
    assert len(workers)==(3 if interrupted else 2)
    assert all('volume-nocopy' in next(v for v in argv if v.startswith('type=volume,src=synthetic_bot_private,')) for argv in workers)
    runtime.worker({'action':'invalidate'})
    ordinary=commands[-1]
    assert not any('volume-nocopy' in v for v in ordinary)
