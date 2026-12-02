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
    kept = tmp_path/'project'; kept.mkdir(); (kept/'synthetic-state').write_text('retained')
    commands = []
    rig.compose = lambda *args: commands.append(('compose', args))
    rig.docker = lambda *args: (commands.append(('docker', args)) or '')
    rig.cleanup()
    assert (kept/'synthetic-state').read_text() == 'retained'
    assert commands[0] == ('compose', ('down','--volumes','--remove-orphans'))
    assert all('prune' not in args for _, args in commands)


def test_project_bind_cannot_redirect_restore_through_a_symlink(tmp_path):
    import pytest
    helper=module('rig')
    config=helper.configuration('ava-qualification-synthetic-test',str(tmp_path),'/tmp/source','sha256:'+'a'*64,'sha256:'+'b'*64)
    unrelated=tmp_path/'unrelated';unrelated.mkdir()
    (tmp_path/'project').symlink_to(unrelated, target_is_directory=True)
    with pytest.raises(ValueError): helper.project_store(config,tmp_path)
