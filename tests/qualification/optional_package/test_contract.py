"""Fast guardrails for the disposable stack; these are not the composed gate."""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def module(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / (name + '.py'))
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


def test_rig_has_no_published_ports_and_isolated_network():
    config = module('rig').configuration('ava-qualification-synthetic-test', '/tmp/synthetic',
                                        '/tmp/source', 'sha256:' + 'a' * 64,
                                        'sha256:' + 'b' * 64)
    assert all(not s.get('ports') for s in config['services'].values())
    assert config['networks']['qualification']['internal'] is True
    assert config['services']['admin_ui']['image'].startswith('sha256:')
    assert config['services']['ava_bot']['mem_limit'] == '256m'


def test_report_never_silently_counts_unrun_or_partial_cases():
    rig = module('rig')
    assert rig.passed({'result': 'pass', 'layer': 'unit'}, 'compose') is False
    assert rig.passed({'result': 'not_run', 'layer': 'compose'}, 'compose') is False
    assert rig.passed({'result': 'pass', 'layer': 'compose'}, 'compose') is True


def test_gate_includes_expanded_removal_and_live_flows():
    rig = module('rig')
    assert set(('K1', 'K2', 'K3', 'K4', 'K5', 'flow1', 'flow3', 'flow6', 'flow7')) <= set(rig.GATE)


def test_gate_is_fail_closed_for_partial_or_wrong_layer_evidence():
    rig = module('rig')
    assert not rig.complete_gate({'A4': {'result': 'pass', 'layer': 'unit'}}, required=('A4',))
    assert not rig.complete_gate({}, required=('A4',))
    assert not rig.complete_gate({'A4': {'result': 'pass', 'layer': 'compose'}}, required=('A4',))
    assert rig.complete_gate({'A4': {'result': 'pass', 'layer': 'unit + compose'}}, required=('A4',))


def test_gate_layers_follow_the_contract_layer_column():
    rig = module('rig')
    assert set(rig.LAYERS) | {'flow1', 'flow3', 'flow6', 'flow7', 'K1', 'K2', 'K3', 'K4', 'K5'} == set(rig.GATE)
    assert rig.complete_gate({'D1': {'result': 'pass', 'layer': 'compose'}}, required=('D1',))
    assert rig.complete_gate({'D2': {'result': 'pass', 'layer': 'image'}}, required=('D2',))
    assert not rig.complete_gate({'D2': {'result': 'pass', 'layer': 'compose'}}, required=('D2',))
    assert not rig.complete_gate({'F5': {'result': 'pass', 'layer': 'compose'}}, required=('F5',))
    assert rig.complete_gate({'F5': {'result': 'pass', 'layer': 'review + compose'}}, required=('F5',))
    assert not rig.complete_gate({'A5': {'result': 'pass', 'layer': 'compose'}}, required=('A5',))


def test_admin_restart_keeps_independent_engine_namespace_and_socket_boundary():
    config = module('rig').configuration('ava-qualification-synthetic-test', '/tmp/synthetic',
                                        '/tmp/source', 'sha256:' + 'a' * 64,
                                        'sha256:' + 'b' * 64)
    services = config['services']
    assert services['admin_ui']['network_mode'] == 'service:namespace'
    assert services['engine']['network_mode'] == 'service:namespace'
    assert 'network_mode' not in services['namespace']
    assert 'network_mode' not in services['peers']
    assert 'network_mode' not in services['docker_proxy']
    holders = [name for name, service in services.items() for mount in service.get('volumes', [])
               if mount.get('source') == '/var/run/docker.sock']
    assert holders == ['docker_proxy']


def test_parallel_rigs_get_disjoint_private_peers_and_reject_public_ranges():
    import pytest
    rig = module('rig')
    config = rig.configuration('ava-qualification-synthetic-test', '/tmp/synthetic',
                                '/tmp/source', 'sha256:' + 'a' * 64,
                                'sha256:' + 'b' * 64, prefix='10.253.241')
    assert config['services']['ava_bot']['environment']['AVA_CHAT_CORE_HOST'] == '10.253.241.4'
    assert config['services']['engine']['environment']['QUALIFICATION_PEER_ORIGIN'] == 'http://10.253.241.5:9090'
    assert config['services']['namespace']['networks']['qualification']['ipv4_address'] == '10.253.241.4'
    with pytest.raises(ValueError):
        rig.configuration('ava-qualification-synthetic-test', '/tmp/synthetic', '/tmp/source', 'a', 'b', prefix='8.8.8')


def test_retained_removal_allows_only_card_retirement_and_scoped_new_expiry():
    import copy
    removal=module('removal')
    before={'retained':{'assistant_actions':'a','agent_audit':'b','agent_action_refs':'c'},
        'cards':[{'receipt':'card','used':0,'expires':600,'item':'draft','digest':'fixed'},
                 {'receipt':'outsider','used':0,'expires':700,'item':'other','digest':'other-fixed'}],
        'card_bindings':{'card':'binding','outsider':'other-binding'},
        'resumes':[{'resume_id':'old','ref_id':'done','outcome':'executed'}],
        'draft_refs':[{'ref_id':'draft','turn_id':'turn','binding':'binding'}]}
    after=copy.deepcopy(before)
    after['cards'][0].update(used=1,expires=0)
    after['resumes'].append({'resume_id':'new','ref_id':'draft','turn_id':'turn','kind':'action','outcome':'expired'})
    removal.assert_retained_settlement(before,after,['binding'])
    for mutation in ('audit','card_digest','card_delete','resume_mutate','resume_drop','unscoped','executed','outsider_card'):
        bad=copy.deepcopy(after)
        if mutation=='audit':bad['retained']['agent_audit']='changed'
        elif mutation=='card_digest':bad['cards'][0]['digest']='changed'
        elif mutation=='card_delete':bad['cards']=[]
        elif mutation=='resume_mutate':bad['resumes'][0]['outcome']='expired'
        elif mutation=='resume_drop':bad['resumes'].pop(0)
        elif mutation=='unscoped':bad['resumes'][1]['ref_id']='unrelated'
        elif mutation=='outsider_card':bad['cards'][1].update(used=1,expires=0)
        else:bad['resumes'][1]['outcome']='executed'
        import pytest
        with pytest.raises(AssertionError):removal.assert_retained_settlement(before,bad,['binding'])
    import pytest
    with pytest.raises(AssertionError):removal.assert_retained_settlement(before,after,['other-binding'])


def test_restart_assertion_requires_exact_old_draft_expiry():
    import ast
    import sqlite3
    tree=ast.parse((ROOT/'scenario.py').read_text())
    helper=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='_lapsed_actions')
    scope={}
    exec(compile(ast.Module(body=[helper],type_ignores=[]),'scenario-helper','exec'),scope)
    with sqlite3.connect(':memory:') as db:
        db.row_factory=sqlite3.Row
        db.executescript('CREATE TABLE chat_action_intents(id TEXT,state TEXT);CREATE TABLE agent_resumes(ref_id TEXT,outcome TEXT);CREATE TABLE agent_turns(turn_id TEXT,state TEXT);CREATE TABLE agent_action_refs(ref_id TEXT,turn_id TEXT);')
        db.execute("INSERT INTO agent_resumes VALUES('old-card','expired')")
        db.execute("INSERT INTO agent_turns VALUES('old-turn','failed')")
        db.execute("INSERT INTO agent_action_refs VALUES('old-card','old-turn')")
        scope['_lapsed_actions'](db,['old-card'])
        import pytest
        with pytest.raises(AssertionError):scope['_lapsed_actions'](db,['unrelated'])
        db.execute("UPDATE agent_resumes SET outcome='executed'")
        with pytest.raises(AssertionError):scope['_lapsed_actions'](db,['old-card'])
        db.execute("UPDATE agent_resumes SET outcome='expired'")
        db.execute("UPDATE agent_turns SET state='awaiting'")
        with pytest.raises(AssertionError):scope['_lapsed_actions'](db,['old-card'])
        db.execute("UPDATE agent_turns SET state='failed'")
        db.execute("INSERT INTO chat_action_intents VALUES('old-card','draft')")
        with pytest.raises(AssertionError):scope['_lapsed_actions'](db,['old-card'])


def test_qualification_admin_hostname_is_not_its_container_selector():
    project='ava-qualification-synthetic-test'
    config=module('rig').configuration(project,'/tmp/synthetic','/tmp/source','sha256:'+'a'*64,'sha256:'+'b'*64)
    admin=config['services']['admin_ui'];env=admin['environment']
    assert admin.get('container_name')==project+'-admin-ui'
    assert env.get('AAVA_ADMIN_UI_CONTAINER_NAME')==admin['container_name']
    assert env.get('HOSTNAME') and env['HOSTNAME']!=admin['container_name']
    assert admin['network_mode']=='service:namespace'  # Keep the offline rig network isolated.


def test_standalone_image_boot_selects_its_own_admin_name():
    settings={'AAVA_ADMIN_UI_CONTAINER_NAME':'compose-admin','HOSTNAME':'synthetic-host'}
    actual=module('image_boot').admin_environment(settings,'standalone-admin')
    assert actual['AAVA_ADMIN_UI_CONTAINER_NAME']=='standalone-admin'
    assert actual['HOSTNAME']=='synthetic-host'
    assert settings['AAVA_ADMIN_UI_CONTAINER_NAME']=='compose-admin'


def test_rig_uses_the_owned_writable_project_bind_as_its_checkout_authority():
    config = module('rig').configuration('ava-qualification-synthetic-test', '/tmp/synthetic',
                                        '/tmp/source', 'sha256:' + 'a'*64, 'sha256:' + 'b'*64)
    admin = config['services']['admin_ui']
    mounts = [m for m in admin['volumes'] if m['target'] == '/app/project']
    assert mounts == [{'type':'bind','source':str(Path('/tmp/synthetic').resolve()/'project'),'target':'/app/project','read_only':False}]
    assert admin['environment']['PROJECT_ROOT'] == '/app/project'
    assert admin['environment']['HOST_PROJECT_ROOT'] == str(Path('/tmp/synthetic').resolve()/'project')
    assert admin['environment']['AGENTS_DB_PATH'].startswith('/app/project/')


def test_project_store_signer_and_physical_backup_follow_actual_mount_and_legacy_volume():
    import copy
    import pytest
    helper = module('rig')
    project = 'ava-qualification-synthetic-test'
    config = helper.configuration(project, '/tmp/synthetic', '/tmp/source', 'sha256:'+'a'*64, 'sha256:'+'b'*64)
    config['volumes']['project_physical_copy'] = {'name':project+'_project_physical_copy'}
    assert helper.project_mount_option(config, '/tmp/synthetic', readonly=True) == 'type=bind,src='+str(Path('/tmp/synthetic').resolve()/'project')+',dst=/app/project,readonly'
    assert helper.physical_copy_pairs(config, '/tmp/synthetic', ['project']) == [(str(Path('/tmp/synthetic').resolve()/'project'), project+'_project_physical_copy', 'bind', 'volume')]
    assert helper.physical_copy_pairs(config, '/tmp/synthetic', ['project'], restore=True) == [(project+'_project_physical_copy', str(Path('/tmp/synthetic').resolve()/'project'), 'volume', 'bind')]
    bad = copy.deepcopy(config)
    next(m for m in bad['services']['admin_ui']['volumes'] if m['target']=='/app/project')['source'] = '/unrelated/store'
    with pytest.raises(ValueError): helper.project_store(bad, '/tmp/synthetic')
    legacy = copy.deepcopy(config)
    mounts = legacy['services']['admin_ui']['volumes']
    mounts[:] = [m for m in mounts if m['target']!='/app/project'] + [{'type':'volume','source':'project','target':'/app/project','read_only':False}]
    assert helper.project_store(legacy, '/tmp/synthetic') == ('volume', project+'_project')
    assert helper.physical_copy_pairs(legacy, '/tmp/synthetic', ['project'], restore=True) == [(project+'_project_physical_copy', project+'_project', 'volume', 'volume')]


def test_rig_cleanup_retains_owned_host_project_evidence(tmp_path):
    run = module('run')
    rig = run.Rig.__new__(run.Rig)
    rig.directory = tmp_path
    rig.project = 'ava-qualification-synthetic-test'
    rig.config = module('rig').configuration(rig.project,str(tmp_path),'/tmp/source','sha256:'+'a'*64,'sha256:'+'b'*64)
    kept = tmp_path/'project'; kept.mkdir(); (kept/'synthetic-state').write_text('retained')
    commands = []
    rig.compose = lambda *args: commands.append(('compose', args))
    rig.docker = lambda *args: (commands.append(('docker', args)) or '')
    rig.cleanup()
    assert (kept/'synthetic-state').read_text() == 'retained'
    assert commands[0][0] == 'docker' and commands[0][1][0] == 'compose'
    assert commands[0][1][-3:] == ('down','--volumes','--remove-orphans')
    assert all('prune' not in args for _, args in commands)


def test_project_bind_cannot_redirect_restore_through_a_symlink(tmp_path):
    import pytest
    helper=module('rig')
    config=helper.configuration('ava-qualification-synthetic-test',str(tmp_path),'/tmp/source','sha256:'+'a'*64,'sha256:'+'b'*64)
    unrelated=tmp_path/'unrelated';unrelated.mkdir()
    (tmp_path/'project').symlink_to(unrelated, target_is_directory=True)
    with pytest.raises(ValueError): helper.project_store(config,tmp_path)


def _withheld_ingress_checks(telegram, slack, admissions):
    """Exercise the actual journey predicate without starting a qualification rig."""
    import ast
    tree = ast.parse((ROOT/'k2fu_journeys.py').read_text())
    helper = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == 'withheld')
    outcome = {'telegram':telegram, 'slack':slack, 'admissions':admissions,
               'probe':{'refused_windows_s':[]}}
    scope = {'outage':lambda *args, **kwargs: outcome, 'verdict':lambda checks, **kwargs: checks}
    exec(compile(ast.Module(body=[helper], type_ignores=[]), 'withheld-journey', 'exec'), scope)
    return scope['withheld']()


def test_withheld_journey_accepts_one_answer_after_semaphore_wait_or_one_uncertain_notice():
    answer = {'answers':1, 'uncertain':0, 'unreachable':0}
    notice = {'answers':0, 'uncertain':1, 'unreachable':0}
    assert all(_withheld_ingress_checks(answer, notice, {'tg':1, 'slack':0}).values())
    assert all(_withheld_ingress_checks(notice, answer, {'tg':1, 'slack':1}).values())


def test_withheld_journey_rejects_missing_multiple_or_unadmitted_answers():
    good = {'answers':0, 'uncertain':1, 'unreachable':0}
    for bad, admissions in [
        ({'answers':0,'uncertain':0,'unreachable':0},0),
        ({'answers':1,'uncertain':1,'unreachable':0},1),
        ({'answers':2,'uncertain':0,'unreachable':0},1),
        ({'answers':1,'uncertain':0,'unreachable':0},0),
        ({'answers':0,'uncertain':1,'unreachable':1},0),
        ({'answers':0,'uncertain':1,'unreachable':0},2),
    ]:
        assert not all(_withheld_ingress_checks(bad, good, {'tg':admissions,'slack':0}).values())
        assert not all(_withheld_ingress_checks(good, bad, {'tg':0,'slack':admissions}).values())


def _legacy_upgrade_outcome(**changes):
    import ast
    tree = ast.parse((ROOT/'k2_journeys.py').read_text())
    helper = next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='legacy_kept_outcome')
    case = {'phase':'old_image_core_only_upgrade', 'previous_image':'old-image', 'candidate_image':'new-image',
            'image_before':'old-image', 'image_after':'old-image', 'same_container':True,
            'transport_reset':True, 'replies':['expired'], 'expired_text':'expired',
            'intent_state':'draft', 'done':0, 'confirmed':0, 'effect_matches':False, 'effect_unchanged':True}
    case.update(changes)
    scope = {}
    exec(compile(ast.Module(body=[helper],type_ignores=[]),'legacy-outcome','exec'),scope)
    return scope['legacy_kept_outcome'](**case)


def test_legacy_core_only_upgrade_records_proved_expiry_or_original_execution_once():
    assert _legacy_upgrade_outcome() == 'expired_old_transport'
    assert _legacy_upgrade_outcome(intent_state='done',done=1,confirmed=1,effect_matches=True,
                                   effect_unchanged=False,replies=['AVA confirmed']) == 'executed_once'


def test_legacy_expiry_exception_never_applies_to_current_package_or_unproved_loss():
    for changes in [
        {'phase':'current_package_core_restart'}, {'phase':'package_upgrade'},
        {'image_before':'new-image'}, {'image_after':'new-image'}, {'candidate_image':'old-image'},
        {'same_container':False}, {'transport_reset':False}, {'replies':[]},
        {'replies':['expired','expired']}, {'intent_state':'done'}, {'done':1},
        {'confirmed':1}, {'effect_unchanged':False},
    ]:
        assert _legacy_upgrade_outcome(**changes) is None


def test_unused_project_volume_cleanup_requires_owned_bind_empty_and_no_consumer(tmp_path):
    import json
    run = module('run'); helper = module('rig')
    for case in ('empty', 'listed_empty', 'listed_nonempty', 'nonempty', 'unknown', 'foreign', 'wrong_name', 'remote', 'malformed', 'error', 'in_use', 'consumer', 'legacy'):
        directory = tmp_path/case; directory.mkdir(); (directory/'project').mkdir()
        (directory/'project'/'host-state').write_text('retained')
        rig = run.Rig.__new__(run.Rig); rig.directory = directory
        rig.project = 'ava-qualification-synthetic-test'
        rig.config = helper.configuration(rig.project,str(directory),'/tmp/source','sha256:'+'a'*64,'sha256:'+'b'*64)
        if case == 'consumer':
            rig.config['services']['engine']['volumes'].append({'type':'volume','source':'project','target':'/extra','read_only':False})
        if case == 'legacy':
            mounts = rig.config['services']['admin_ui']['volumes']
            mounts[:] = [m for m in mounts if m['target']!='/app/project'] + [{'type':'volume','source':'project','target':'/app/project','read_only':False}]
        commands = []; records = []
        rig.compose = lambda *args: commands.append(('compose',args))
        rig.record = lambda *args: records.append(args)
        def docker(*args):
            commands.append(('docker',args))
            if args[0] == 'compose': return ''
            if args[:2] == ('volume','ls'): return rig.project+'_project' if case.startswith('listed_') else ''
            if args[:2] == ('volume','inspect'):
                if case=='malformed': return '[null]'
                labels = ({'com.docker.compose.project':rig.project,'com.docker.compose.volume':'project'} if case.startswith('listed_')
                          else {} if case=='unknown' else {'com.ava.qualification.project':'foreign' if case=='foreign' else rig.project})
                return json.dumps([{'Name':rig.project+('_other' if case=='wrong_name' else '_project'),'Labels':labels,'Driver':'local','Options':{'type':'nfs'} if case=='remote' else None}])
            if args[0] == 'run':
                if case=='error': raise RuntimeError('synthetic inspection failure')
                return 'nonempty' if case in ('nonempty','listed_nonempty') else 'empty'
            if args[:2] == ('volume','rm'):
                if case=='in_use': raise RuntimeError('synthetic concurrent consumer')
                return ''
            raise AssertionError(args)
        rig.docker = docker
        original_config = json.loads(json.dumps(rig.config))
        rig.cleanup()
        assert rig.config == original_config
        if case != 'legacy':
            down = [args for kind,args in commands if kind=='docker' and args[0]=='compose']
            assert len(down) == 1
            plan = json.loads(Path(down[0][2]).read_text())
            assert all(v['name'] != rig.project+'_project' for v in plan['volumes'].values())
            assert all(m.get('source') != 'project' for service in plan['services'].values()
                       for m in service.get('volumes',[]) if m['type']=='volume')
            assert not any(kind=='compose' and '--volumes' in args for kind,args in commands)
        removed = [args for kind,args in commands if kind=='docker' and args[:2]==('volume','rm')]
        assert bool(removed) == (case in ('empty','listed_empty','in_use'))
        if removed: assert removed == [('volume','rm',rig.project+'_project')]
        runs = [args for kind,args in commands if kind=='docker' and args[0]=='run']
        if runs:
            assert '--pull' in runs[0] and 'never' in runs[0] and '--network' in runs[0] and 'none' in runs[0]
            assert '--read-only' in runs[0] and '--cap-drop' in runs[0] and 'ALL' in runs[0]
            assert any('readonly,volume-nocopy' in arg for arg in runs[0])
            assert 'signal.alarm(5)' in runs[0][-1] and 'next(entries,None)' in runs[0][-1]
        assert (directory/'project'/'host-state').read_text() == 'retained'
        if case=='in_use': assert records[-1][1]['result'] == 'retained'


def test_new_host_bind_rig_labels_only_its_unused_compatibility_volume_for_cleanup(tmp_path):
    run = module('run'); helper = module('rig')
    rig = run.Rig.__new__(run.Rig); rig.directory=tmp_path; rig.project='ava-qualification-synthetic-test'
    (tmp_path/'project').mkdir()
    rig.config=helper.configuration(rig.project,str(tmp_path),'/tmp/source','sha256:'+'a'*64,'sha256:'+'b'*64)
    commands=[]
    rig.compose=lambda *args: commands.append(('compose',args))
    rig.docker=lambda *args: (commands.append(('docker',args)) or '')
    rig.wait=lambda *args, **kwargs: None
    rig.prepare()
    assert commands[0] == ('docker',('volume','create','--label','com.ava.qualification.project='+rig.project,rig.project+'_project'))
    assert any('type=bind,src='+str(tmp_path/'project')+',dst=/vol/project-store' in args for kind,args in commands if kind=='docker')


def test_rig_preserves_exact_shipped_bot_hardening_and_public_mount_directions():
    import yaml
    shipped = yaml.safe_load((ROOT.parents[2]/'docker-compose.yml').read_text())['services']['ava_bot']
    config = module('rig').configuration('ava-qualification-synthetic-test','/tmp/synthetic','/tmp/source','sha256:'+'a'*64,'sha256:'+'b'*64)
    bot = config['services']['ava_bot']
    for key in ('read_only','user','cap_drop','security_opt','tmpfs','stop_grace_period','mem_limit','restart'):
        assert bot.get(key) == shipped[key]
    wiring = {'image','build','command','environment','volumes','networks','extra_hosts'}
    assert {key:value for key,value in bot.items() if key not in wiring} == {key:value for key,value in shipped.items() if key not in wiring}
    expected = []
    for value in shipped['volumes']:
        source, target, mode = value.split(':')
        expected.append({'type':'volume','source':source,'target':target,'read_only':mode=='ro'})
    assert [m for m in bot['volumes'] if m['type']=='volume'] == expected
    admin = config['services']['admin_ui']
    public = next(m for m in admin['volumes'] if m['target']=='/run/ava-chat-public')
    assert public == {'type':'volume','source':'bot_public','target':'/run/ava-chat-public','read_only':True}
    assert next(m for m in bot['volumes'] if m['target']=='/run/ava-chat-public')['read_only'] is False


def test_shipped_summary_image_row_rejects_not_ready_or_weakened_hardening():
    import ast
    import copy
    tree=ast.parse((ROOT/'k2fu_journeys.py').read_text())
    helpers=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in ('_status_bytes','shipped_status_checks')]
    scope={};exec(compile(ast.Module(body=helpers,type_ignores=[]),'shipped-status-checks','exec'),scope)
    shipped=module('rig').shipped_bot_service()
    names={value.split(':')[0]:{'name':'synthetic_'+value.split(':')[0]} for value in shipped['volumes']}
    bot={'Config':{'User':'1000:1000'},'HostConfig':{'ReadonlyRootfs':True,'CapDrop':['ALL'],'CapAdd':None,
         'SecurityOpt':['no-new-privileges:true'],'Tmpfs':{'/tmp':'size=67108864'},'Memory':268435456,'RestartPolicy':{'Name':'unless-stopped'}},
         'Mounts':[{'Destination':target,'Name':names[name]['name'],'Type':'volume','RW':mode=='rw'}
                   for name,target,mode in (v.split(':') for v in shipped['volumes'])]}
    admin={'Mounts':[{'Destination':'/run/ava-chat-public','Name':names['bot_public']['name'],'Type':'volume','RW':False}]}
    files={'uid':1000,'private_status':True,'alive':True,'public_status':True,'public_uid':1000,'public_mode':0o644}
    view={'http':200,'connection':{'status':'online'}}
    def check(b=bot,a=admin,v=view,f=files):return scope['shipped_status_checks'](shipped,names,b,a,v,f)
    assert all(check().values())
    for field,value in [('ReadonlyRootfs',False),('Tmpfs',{}),('Tmpfs',{'/tmp':'size=32m'}),
                        ('CapAdd',['SYS_ADMIN']),('SecurityOpt',['no-new-privileges:false'])]:
        bad=copy.deepcopy(bot);bad['HostConfig'][field]=value
        assert not all(check(b=bad).values())
    bad=copy.deepcopy(admin);bad['Mounts'][0]['RW']=True
    assert not all(check(a=bad).values())
    assert not all(check(v={'http':200,'connection':{'status':'not_ready'}}).values())
    for key,value in [('public_status',False),('private_status',False),('alive',False),('public_uid',0),('public_mode',0o666)]:
        assert not all(check(f={**files,key:value}).values())


def test_public_status_isolation_row_requires_distinct_mount_and_real_control():
    import ast
    tree=ast.parse((ROOT/'k2fu_journeys.py').read_text())
    fn=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='public_status_isolation_checks')
    scope={};exec(compile(ast.Module(body=[fn],type_ignores=[]),'public-status-isolation','exec'),scope)
    online={'connection':{'status':'online'}};unknown={'connection':{'status':'not_ready'}}
    check=scope['public_status_isolation_checks']
    assert all(check(online,[online],online,'shared','empty','shared',True).values())
    assert not all(check(online,[unknown],online,'shared','empty','shared',True).values())
    assert not all(check(online,[],online,'shared','empty','shared',True).values())
    assert not all(check(online,[online],unknown,'shared','empty','shared',True).values())
    assert not all(check(online,[online],online,'shared','shared','shared',True).values())
    assert not all(check(online,[online],online,'shared','empty','other',True).values())
    assert not all(check(online,[online],online,'shared','empty','shared',False).values())

    assert not all(check(online,[{'connection':{'status':'online','clock':{'reason':'clock_moved_back'}}}],online,'shared','empty','shared',True).values())


def test_typing_row_requires_admitted_chat_timing_and_stops_at_ownership_end():
    import ast
    tree = ast.parse((ROOT / 'k2fu_journeys.py').read_text())
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'typing_progress_checks')
    scope = {}; exec(compile(ast.Module(body=[fn], type_ignores=[]), 'typing-progress', 'exec'), scope)
    check = scope['typing_progress_checks']
    turn = {'turn_id': 'synthetic-turn', 'admitted_at': 100.0, 'state': 'finished'}
    actions = [{'method': 'sendChatAction', 'chat_id': '10973', 'action': 'typing', 'at': 104.0}]
    assert all(check(10973, turn, actions, 115.0, 116.0, 122.0).values())
    for bad in ([], [{**actions[0], 'at': 106.01}], [{**actions[0], 'at': 99.0}],
                [{**actions[0], 'chat_id': '10974'}], [{**actions[0], 'action': 'upload_photo'}],
                [{**actions[0], 'method': 'sendMessage'}], actions + [{**actions[0], 'at': 117.0}]):
        assert not all(check(10973, turn, bad, 115.0, 116.0, 122.0).values())
    assert not all(check(10973, {**turn, 'state': 'running'}, actions, 115.0, 116.0, 122.0).values())
    assert not all(check(10973, turn, actions, 105.0, 106.0, 112.0).values())
    assert not all(check(10973, turn, actions, 115.0, 116.0, 119.0).values())
    assert not all(check(10973, turn, actions + [{**actions[0], 'at': 124.0}],
                         115.0, 116.0, 130.0, retired_at=123.0).values())


def test_typing_retirement_observation_keeps_real_working_turn_and_boot_barrier():
    import ast
    tree = ast.parse((ROOT / 'k2fu_journeys.py').read_text())
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'typing_group')
    text = ast.get_source_segment((ROOT / 'k2fu_journeys.py').read_text(), fn)
    assert 'completion_delay=15' in text
    assert "working_when_retirement_requested = turn['state'] in ('admitted', 'running')" in text
    assert "rig.compose('stop', '-t', '30', 'ava_bot')" in text
    assert 'time.sleep(6)' in text
    assert "R.peer_state(rig)['actions']" in text
    assert 'boot_id' not in text and 'Health' not in text
    peers = (ROOT / 'peers.py').read_text()
    assert "actions.append({'method': method, 'chat_id': str(body.get('chat_id')), 'action': body.get('action'), 'at': time.time()})" in peers


def test_admin_phone_trust_mount_matches_shipped_read_only_mode():
    import yaml
    rig = module('rig')
    shipped = yaml.safe_load((ROOT.parents[2] / 'docker-compose.yml').read_text())['services']['admin_ui']
    expected = [m for m in shipped['volumes'] if m.split(':')[1] == '/var/lib/ava-phone-trust']
    assert expected == ['phone_trust:/var/lib/ava-phone-trust:ro']
    config = rig.configuration('ava-qualification-synthetic-test', '/tmp/synthetic', '/tmp/source',
                               'sha256:' + 'a' * 64, 'sha256:' + 'b' * 64)
    mounts = [m for m in config['services']['admin_ui']['volumes'] if m['target'] == '/var/lib/ava-phone-trust']
    assert mounts == [{'type': 'volume', 'source': 'phone_trust',
                       'target': '/var/lib/ava-phone-trust', 'read_only': True}]
