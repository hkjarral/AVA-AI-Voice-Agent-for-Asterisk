"""The shared preparation projection never manufactures an observed result."""
import importlib.util
import json
from pathlib import Path

import pytest


SOURCE = Path(__file__).resolve().parents[1] / 'cli/internal/prepare8/report.py'
spec = importlib.util.spec_from_file_location('upgrade_prep_report', SOURCE)
report = importlib.util.module_from_spec(spec)
spec.loader.exec_module(report)

STAMP = '2026-11-27T12:00:00Z'


def test_included_account_notice_uses_only_the_known_report_action():
    options = dict(checked_at=STAMP, generation='a'*64, target={}, backup={}, record={}, can_record=False)
    included = report.build_report_v2({}, target_note_ids=('account_migration_included',), **options)
    assert 'account_migration_included' in item(included, 'target')['actions']
    unknown = report.build_report_v2({}, target_note_ids=('unknown',), **options)
    assert 'unknown' not in item(unknown, 'target')['actions']
IDS = ['server', 'ownership', 'accounts', 'config_agents', 'active_calls', 'backup', 'target']
# Every file identity field except st_atime: a logical read, including a fixture's own, may advance it
# (relatime) when a second boundary passes.
IDENTITY_FIELDS = ('st_dev', 'st_ino', 'st_mode', 'st_uid', 'st_gid', 'st_nlink', 'st_size', 'st_mtime_ns', 'st_ctime_ns')


def identity(st):
    return tuple(getattr(st, field) for field in IDENTITY_FIELDS)


def item(result, name):
    return next(value for value in result['items'] if value['id'] == name)


def observed(reason, state='pass', **extra):
    return {'state':state,'reason':reason,'checked_at':STAMP,**extra}


def test_initial_report_is_unchecked_and_has_no_ready_or_upgrade_claim():
    result = report.build_report()
    assert result['schema_version'] == 1
    assert [value['id'] for value in result['items']] == IDS
    assert all(value['state'] == 'not_checked' and value['checked_at'] is None for value in result['items'])
    assert result['can_record'] is False and result['can_upgrade'] is False
    assert report.build_report() == result


def test_observed_idle_zero_differs_from_missing_or_unreachable_calls():
    good = report.build_report({'active_calls':observed('calls_idle',reachable=True,counts={'active_calls':0})})
    assert item(good,'active_calls')['state'] == 'pass'
    assert item(good,'active_calls')['counts'] == {'active_calls':0}
    unknown = report.build_report({'active_calls':observed('calls_unavailable','not_observed')})
    assert item(unknown,'active_calls')['state'] == 'not_observed'
    assert item(unknown,'active_calls')['checked_at'] == STAMP
    assert 'counts' not in item(unknown,'active_calls')


@pytest.mark.parametrize('reachable', [None,False,'true',1])
def test_zero_without_positive_reachability_is_not_a_pass(reachable):
    result = report.build_report({'active_calls':observed('calls_idle',reachable=reachable,counts={'active_calls':0})})
    assert item(result,'active_calls')['state'] == 'not_observed'


@pytest.mark.parametrize('value', [-1,True,'0',0.5,10001,float('nan'),float('inf')])
def test_invalid_counts_do_not_become_an_observation(value):
    result = report.build_report({'active_calls':observed('calls_idle',reachable=True,counts={'active_calls':value})})
    assert item(result,'active_calls')['state'] == 'not_observed'
    json.dumps(result,allow_nan=False)


def test_one_failed_check_does_not_erase_other_observations_or_invent_checked_times():
    result = report.build_report({'server':observed('server_available'),
        'config_agents':observed('config_unavailable','not_observed')})
    assert item(result,'server')['state'] == 'pass'
    assert item(result,'config_agents')['state'] == 'not_observed'
    assert item(result,'ownership')['state'] == 'not_checked'
    assert item(result,'ownership')['checked_at'] is None


def test_known_invalid_configuration_is_a_failure_not_an_unobserved_check():
    result = report.build_report({'config_agents':observed('config_invalid','fail')})
    assert item(result,'config_agents') == {
        'id':'config_agents','state':'fail','reason':'config_invalid',
        'actions':['review_settings'],'checked_at':STAMP}
    assert item(result,'server')['state'] == 'not_checked'


@pytest.mark.parametrize('reason', ['input_changed','input_too_large'])
def test_unstable_or_oversized_input_is_not_checked_and_never_gets_a_pass_age(reason):
    result = report.build_report({'config_agents':observed(reason,'not_checked')})
    assert item(result,'config_agents') == {
        'id':'config_agents','state':'not_checked','reason':reason,
        'actions':['check_again'],'checked_at':None}


@pytest.mark.parametrize('counts', [
    {'agents':0,'active_agents':0,'default_agents':0},
    {'agents':1,'active_agents':2,'default_agents':1},
    {'agents':2,'active_agents':2,'default_agents':2},
    {'agents':2,'active_agents':0,'default_agents':1},
    {'agents':True,'active_agents':1,'default_agents':1},
    {'agents':10001,'active_agents':1,'default_agents':1},
])
def test_inconsistent_agent_census_cannot_be_presented_as_readable_and_ready(counts):
    result = report.build_report({'config_agents':observed('agents_readable',counts=counts)})
    assert item(result,'config_agents')['state'] == 'not_observed'


def test_reports_do_not_share_mutable_actions_or_count_values():
    source={'config_agents':observed('config_agents_compatible',counts={'agents':1,'active_agents':1,'default_agents':1})}
    result=report.build_report(source)
    item(result,'server')['actions'].append('private-sentinel')
    item(result,'config_agents')['counts']['agents']=100
    fresh=report.build_report(source)
    assert item(fresh,'server')['actions'] == ['run_checks']
    assert item(fresh,'config_agents')['counts']['agents'] == 1


def test_fixed_reason_and_action_codes_never_echo_arbitrary_source_fields():
    sentinel = 'synthetic-private-value-' + 'x'*20000
    result = report.build_report({'server':observed(sentinel, detail=sentinel, path=sentinel),
        'config_agents':observed('config_agents_compatible',counts={'agents':2,'active_agents':2,'default_agents':1},
            prompt=sentinel, raw_rows=[sentinel], password=sentinel, provider_url=sentinel)})
    encoded = json.dumps(result,allow_nan=False)
    assert sentinel not in encoded and len(encoded.encode()) < 16384
    invalid = item(result,'server')
    assert invalid['reason'] == 'invalid_observation'
    assert invalid['actions'] == ['check_again']
    assert item(result,'config_agents')['counts'] == {'agents':2,'active_agents':2,'default_agents':1}


@pytest.mark.parametrize('stamp', ['private-sentinel', '2026-99-99T12:00:00Z', '', None])
def test_observed_result_requires_a_valid_checked_time(stamp):
    result = report.build_report({'server':{'state':'pass','reason':'server_available','checked_at':stamp}})
    assert item(result,'server')['state'] == 'not_observed'
    assert item(result,'server')['checked_at'] is None
    assert 'private-sentinel' not in json.dumps(result)


def test_partial_or_even_complete_internal_observations_do_not_write_or_offer_a_record():
    result = report.build_report({
        'server':observed('server_available'), 'ownership':observed('ownership_matches'),
        'accounts':observed('accounts_readable',counts={'accounts':1,'disabled_accounts':0,'password_change_required':0}),
        'config_agents':observed('config_agents_compatible',counts={'agents':1,'active_agents':1,'default_agents':1}),
        'active_calls':observed('calls_idle',reachable=True,counts={'active_calls':0}),
        'backup':observed('backup_verified'), 'target':observed('target_resolved'),
    })
    assert all(value['state'] == 'pass' for value in result['items'])
    assert result['can_record'] is False and result['can_upgrade'] is False


@pytest.mark.parametrize('facts', [[], 'private-sentinel', {str(index):{} for index in range(8)}])
def test_malformed_or_oversized_observation_map_is_bounded_and_unavailable(facts):
    result = report.build_report(facts)
    assert len(result['items']) == 7
    assert all(value['state'] == 'not_observed' for value in result['items'])
    assert 'private-sentinel' not in json.dumps(result)


def agent_database(tmp_path, rows=(), *, wal=False, schema=None):
    """Use the actual7.x schema text without importing/constructing its store."""
    import ast
    import sqlite3
    source=Path(__file__).resolve().parents[1]/'admin_ui/backend/agents_store.py'
    if schema is None:
        schema=next(ast.literal_eval(node.value) for node in ast.parse(source.read_text()).body
                    if isinstance(node,ast.Assign) and any(isinstance(target,ast.Name) and target.id=='SCHEMA' for target in node.targets))
    path=tmp_path/'agents.db';connection=sqlite3.connect(path)
    if wal: connection.execute('PRAGMA journal_mode=WAL')
    connection.executescript(schema)
    for index,(slug,active,default) in enumerate(rows):
        connection.execute('INSERT INTO agents(id,slug,display_name,provider,prompt,is_active,is_default,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)',
            (str(index),slug,'synthetic private name','local','synthetic-private-prompt',active,default,'synthetic','synthetic'))
    connection.commit()
    return path,connection


def family(path, *, content=True):
    import hashlib
    result={}
    for candidate in [path,*[Path(str(path)+suffix) for suffix in ('-wal','-shm','-journal')]]:
        if candidate.exists():
            st=candidate.stat()
            result[candidate.name]={'identity':(st.st_dev,st.st_ino,st.st_mode,st.st_uid,st.st_gid),
                                    'size':st.st_size}
            if content: result[candidate.name]['sha256']=hashlib.sha256(candidate.read_bytes()).hexdigest()
    return result


def census(path, *, worker=False):
    observation=report._observe_agents(path,STAMP) if worker else report.observe_agents(path,checked_at=STAMP)
    # This helper tests the partial census protocol, not the final report item.
    return observation


def test_real_committed_wal_rows_are_current_and_only_fixed_census_columns_are_queried(tmp_path,monkeypatch):
    import sqlite3
    path,writer=agent_database(tmp_path,[('first',1,1)],wal=True)
    writer.execute("INSERT INTO agents(id,slug,display_name,provider,prompt,is_active,is_default,created_at,updated_at) VALUES('second','second','private','local','secret',1,0,'x','x')");writer.commit()
    before=family(path);statements=[];uris=[];connect=sqlite3.connect
    def observed(database_url,*args,**kwargs):
        uris.append((database_url,kwargs));conn=connect(database_url,*args,**kwargs);conn.set_trace_callback(statements.append);return conn
    monkeypatch.setattr(report.sqlite3,'connect',observed)
    try:
        result=census(path,worker=True)
        assert result['reason']=='agents_readable' and result['state']=='pass'
        assert result['counts']=={'agents':2,'active_agents':2,'default_agents':1,'slug_collisions':0}
        after=family(path)
        assert after[path.name]==before[path.name] and after[path.name+'-wal']==before[path.name+'-wal']
        assert after[path.name+'-shm']['identity']==before[path.name+'-shm']['identity']
        assert all('mode=ro' in uri and 'immutable' not in uri and kw.get('uri') is True for uri,kw in uris)
        assert all('prompt' not in sql.lower() and 'select *' not in sql.lower() for sql in statements)
        assert not any(sql.lstrip().lower().startswith(('insert','update','delete','create','alter','vacuum','attach')) for sql in statements)
        assert all('wal_checkpoint' not in sql.lower() for sql in statements)
        assert 'private' not in json.dumps(result) and 'secret' not in json.dumps(result)
    finally:writer.close()


@pytest.mark.parametrize('rows,reason,state',[
    ([], 'agents_missing','attention'),
    ([('first',1,1)],'agents_readable','pass'),
    ([('first',1,0)],'config_invalid','fail'),
    ([('first',0,1)],'config_invalid','fail'),
    ([('first',2,1)],'config_invalid','fail'),
    ([('BAD private slug',1,1)],'config_invalid','fail'),
])
def test_agent_census_truth_states_without_store_initialization(tmp_path,rows,reason,state):
    path,connection=agent_database(tmp_path,rows);connection.close();before=family(path)
    result=census(path,worker=True)
    assert (result['reason'],result['state'])==(reason,state)
    assert family(path)==before
    assert result['checked_at']==STAMP


def test_older_schema_is_attention_without_migration(tmp_path):
    import sqlite3
    path=tmp_path/'agents.db';conn=sqlite3.connect(path);conn.execute('CREATE TABLE agents(slug TEXT,is_active INTEGER,is_default INTEGER)');conn.commit();conn.close()
    before=family(path)
    assert census(path)['reason']=='agents_older_schema'
    assert family(path)==before


@pytest.mark.parametrize('kind',['missing','corrupt','symlink_main','symlink_wal','fifo_shm'])
def test_unavailable_families_have_no_source_text_or_fallback_creation(tmp_path,kind):
    import os
    path=tmp_path/'agents.db'
    if kind=='corrupt':path.write_bytes(b'synthetic-private-database-value')
    elif kind!='missing':
        path,connection=agent_database(tmp_path,[('first',1,1)]);connection.close()
        if kind=='symlink_main':
            target=tmp_path/'original.db';path.rename(target);path.symlink_to(target)
        elif kind=='symlink_wal':Path(str(path)+'-wal').symlink_to(path)
        else:os.mkfifo(str(path)+'-shm')
    def snapshot():
        return {p.name:identity(p.lstat()) for p in tmp_path.iterdir()}
    inventory=snapshot()
    result=census(path)
    assert result['state']=='not_observed' and result['reason']=='config_unavailable'
    assert 'synthetic-private' not in json.dumps(result)
    assert snapshot()==inventory


@pytest.mark.parametrize('kind',['main','wal','columns','rows'])
def test_size_schema_and_row_budgets_are_not_checked_not_a_truncated_pass(tmp_path,kind,monkeypatch):
    path,connection=agent_database(tmp_path,[('first',1,1)])
    if kind=='rows':
        monkeypatch.setattr(report,'MAX_COUNT',1)
        connection.execute("INSERT INTO agents(id,slug,display_name,provider,prompt,is_active,is_default,created_at,updated_at) VALUES('second','second','private','local','secret',1,0,'x','x')");connection.commit()
    connection.close()
    if kind=='main':monkeypatch.setattr(report,'MAX_MAIN_BYTES',1)
    elif kind=='wal':
        Path(str(path)+'-wal').write_bytes(b'oversized');monkeypatch.setattr(report,'MAX_WAL_BYTES',1)
    elif kind=='columns':monkeypatch.setattr(report,'MAX_SCHEMA_COLUMNS',1)
    before=family(path)
    result=census(path,worker=True)
    assert result['state']=='not_checked' and result['reason']=='input_too_large'
    assert result['checked_at'] is None and 'counts' not in result
    assert family(path)==before


def test_database_replacement_is_not_checked_even_if_rows_are_identical(tmp_path,monkeypatch):
    import shutil
    path,conn=agent_database(tmp_path,[('first',1,1)]);conn.close()
    connect=report.sqlite3.connect
    def replace(database_url,*args,**kwargs):
        replacement=tmp_path/'replacement.db';shutil.copyfile(path,replacement);replacement.replace(path)
        return connect(database_url,*args,**kwargs)
    monkeypatch.setattr(report.sqlite3,'connect',replace)
    result=census(path,worker=True)
    assert result['reason']=='input_changed' and result['checked_at'] is None


def test_concurrent_wal_commit_and_checkpoint_never_return_a_stale_pass(tmp_path,monkeypatch):
    path,writer=agent_database(tmp_path,[('first',1,1)],wal=True)
    connect=report.sqlite3.connect;changed=[]
    def observe(database_url,*args,**kwargs):
        conn=connect(database_url,*args,**kwargs)
        def concurrent(sql):
            if 'SELECT CASE' in sql and not changed:
                changed.append(True)
                writer.execute("INSERT INTO agents(id,slug,display_name,provider,prompt,is_active,is_default,created_at,updated_at) VALUES('second','second','private','local','secret',1,0,'x','x')");writer.commit()
                writer.execute('PRAGMA wal_checkpoint(PASSIVE)').fetchall()
        conn.set_trace_callback(concurrent);return conn
    monkeypatch.setattr(report.sqlite3,'connect',observe)
    try:
        result=census(path,worker=True)
        assert changed and result['reason']=='input_changed' and result['state']=='not_checked'
        assert 'counts' not in result and result['checked_at'] is None
    finally:writer.close()


def test_busy_database_is_bounded_and_unobserved_without_sql_writes(tmp_path):
    import time
    path,writer=agent_database(tmp_path,[('first',1,1)])
    writer.execute('BEGIN EXCLUSIVE')
    try:
        started=time.monotonic();result=census(path)
        assert time.monotonic()-started<0.75
        assert result['state']=='not_observed' and result['reason']=='config_unavailable'
    finally:writer.rollback();writer.close()


def test_expired_query_budget_is_unobserved_and_closes_connection(tmp_path,monkeypatch):
    path,conn=agent_database(tmp_path,[('first',1,1)]);conn.close()
    monkeypatch.setattr(report,'QUERY_SECONDS',0)
    result=census(path,worker=True)
    assert result['state']=='not_observed' and result['reason']=='config_unavailable'


def test_readonly_wal_open_may_create_sqlite_bookkeeping_but_never_business_data(tmp_path):
    path,writer=agent_database(tmp_path,[('first',1,1)],wal=True);writer.close()
    before=path.read_bytes();file_identity=identity(path.stat())
    result=census(path)
    assert result['reason']=='agents_readable' and result['counts']['agents']==1
    assert path.read_bytes()==before and identity(path.stat())==file_identity
    assert set(p.name for p in tmp_path.iterdir())<={'agents.db','agents.db-wal','agents.db-shm'}


def test_wal_reown_without_frames_is_sqlite_scratch_not_a_changed_input(tmp_path):
    import os
    import time
    path,writer=agent_database(tmp_path,[('first',1,1)],wal=True)
    wal=Path(str(path)+'-wal');handles=[]
    try:
        before=report._family_witness(path,handles)
        # A read-only open as root re-owns the WAL: only its ctime moves.
        witnessed=wal.stat();time.sleep(.05);os.chown(wal,witnessed.st_uid,witnessed.st_gid)
        after=wal.stat()
        assert after.st_ctime_ns!=witnessed.st_ctime_ns
        assert (after.st_size,after.st_mtime_ns)==(witnessed.st_size,witnessed.st_mtime_ns)
        report._check_family(path,before,handles)
    finally:
        for fd in handles:os.close(fd)
        writer.close()


@pytest.mark.parametrize('wal',[True,False])
def test_committed_rows_after_the_witness_remain_a_changed_input(tmp_path,wal):
    import os
    path,writer=agent_database(tmp_path,[('first',1,1)],wal=wal);handles=[]
    try:
        before=report._family_witness(path,handles)
        writer.execute("INSERT INTO agents(id,slug,display_name,provider,prompt,is_active,is_default,created_at,updated_at) VALUES('second','second','private','local','secret',1,0,'x','x')");writer.commit()
        with pytest.raises(report._ChangedInput):report._check_family(path,before,handles)
    finally:
        for fd in handles:os.close(fd)
        writer.close()


def test_census_child_fd_lifecycle_preserves_serving_process_sqlite_lock(tmp_path):
    import sqlite3
    import subprocess
    import sys
    path,writer=agent_database(tmp_path,[('first',1,1)])
    probe="""import sqlite3,sys
c=sqlite3.connect(sys.argv[1],timeout=0)
try:
 c.execute('BEGIN IMMEDIATE');print('acquired');c.rollback()
except sqlite3.OperationalError: print('blocked')
finally:c.close()
"""
    writer.execute('BEGIN IMMEDIATE')
    def contender():return subprocess.check_output([sys.executable,'-I','-c',probe,str(path)],text=True,timeout=2).strip()
    try:
        assert contender()=='blocked'
        assert census(path)['reason']=='agents_readable'
        assert contender()=='blocked'
    finally:writer.rollback();writer.close()


def test_collector_child_does_not_inherit_credentials_or_open_application_fds(tmp_path,monkeypatch):
    import os
    import sys
    path=tmp_path/'private-descriptor';path.write_text('synthetic-private-value')
    fd=os.open(path,os.O_RDONLY);os.set_inheritable(fd,True)
    monkeypatch.setenv('AAVA_TEST_PASSWORD','synthetic-private-value')
    popen=report.subprocess.Popen;calls=[]
    def launch(argv,**kwargs):
        calls.append(kwargs);return popen(argv,**kwargs)
    monkeypatch.setattr(report.subprocess,'Popen',launch)
    script="""import json,os,sys
try:os.fstat(int(sys.argv[1]));visible=True
except OSError:visible=False
print(json.dumps({'fd_visible':visible,'credential_visible':'AAVA_TEST_PASSWORD' in os.environ}))
"""
    try:
        result=json.loads(report._collect_process([sys.executable,'-I','-c',script,str(fd)]))
        assert result=={'fd_visible':False,'credential_visible':False}
        assert calls[0]['close_fds'] is True and calls[0]['start_new_session'] is True
        assert set(calls[0]['env'])=={'PATH','LC_ALL'}
    finally:os.close(fd)


@pytest.mark.parametrize('kind',['timeout','oversized','nonzero','interrupt'])
def test_collector_failure_or_interruption_reaps_its_only_owned_child(tmp_path,monkeypatch,kind):
    import sys
    import time
    popen=report.subprocess.Popen;children=[]
    def launch(argv,**kwargs):
        process=popen(argv,**kwargs);children.append(process);return process
    monkeypatch.setattr(report.subprocess,'Popen',launch)
    monkeypatch.setattr(report,'PROCESS_SECONDS',0.15)
    script={'timeout':'import time;time.sleep(10)','oversized':"import sys,time;sys.stdout.write('x'*20000);sys.stdout.flush();time.sleep(10)",
            'nonzero':"import sys;sys.stderr.write('synthetic-private-value');sys.exit(2)",
            'interrupt':'import time;time.sleep(10)'}[kind]
    if kind=='interrupt':
        selector=report.selectors.DefaultSelector
        def interrupted():
            instance=selector()
            def stop(*args):raise KeyboardInterrupt
            instance.select=stop
            return instance
        monkeypatch.setattr(report.selectors,'DefaultSelector',interrupted)
    started=time.monotonic()
    with pytest.raises(KeyboardInterrupt if kind=='interrupt' else report._UnavailableInput):
        report._collect_process([sys.executable,'-I','-c',script])
    assert time.monotonic()-started<1
    assert len(children)==1 and children[0].poll() is not None
    assert children[0].stdout.closed


def test_agent_duplicate_slug_is_attention_without_returning_names(tmp_path):
    import ast
    source=Path(__file__).resolve().parents[1]/'admin_ui/backend/agents_store.py'
    schema=next(ast.literal_eval(node.value) for node in ast.parse(source.read_text()).body
        if isinstance(node,ast.Assign) and any(isinstance(target,ast.Name) and target.id=='SCHEMA' for target in node.targets))
    schema=schema.replace('slug TEXT NOT NULL UNIQUE','slug TEXT NOT NULL')
    path,conn=agent_database(tmp_path,[('first',1,1),('first',1,0)],schema=schema);conn.close()
    result=census(path)
    assert result['reason']=='agent_slug_collisions' and result['state']=='attention'
    assert result['counts']['slug_collisions']==1 and 'first' not in json.dumps(result)


def test_real_query_progress_deadline_interrupts_a_large_census(tmp_path,monkeypatch):
    path,connection=agent_database(tmp_path,[('first',1,1)])
    connection.executemany('INSERT INTO agents(id,slug,display_name,provider,prompt,is_active,is_default,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)',
        [(str(i),'agent_'+str(i),'private','local','secret',1,0,'x','x') for i in range(1,2000)])
    connection.commit();connection.close()
    clock=[0.0]
    def tick():clock[0]+=.01;return clock[0]
    monkeypatch.setattr(report.time,'monotonic',tick)
    monkeypatch.setattr(report,'QUERY_SECONDS',.025)
    result=census(path,worker=True)
    assert clock[0]>.1
    assert result['reason']=='config_unavailable' and result['state']=='not_observed'
    assert 'counts' not in result


def test_collector_setup_error_after_launch_still_reaps_child(monkeypatch):
    import sys
    children=[];popen=report.subprocess.Popen
    def launch(argv,**kwargs):
        process=popen(argv,**kwargs);children.append(process);return process
    monkeypatch.setattr(report.subprocess,'Popen',launch)
    def unavailable_selector():raise OSError('synthetic-private-value')
    monkeypatch.setattr(report.selectors,'DefaultSelector',unavailable_selector)
    try:
        with pytest.raises(OSError):report._collect_process([sys.executable,'-I','-c','import time;time.sleep(10)'])
        assert len(children)==1 and children[0].poll() is not None
        assert children[0].stdout.closed
    finally:
        # RED cleanup is fixture-owned, never leave its deliberately held child.
        for process in children:
            if process.poll() is None:process.kill()
            process.wait()
            if not process.stdout.closed:process.stdout.close()


def test_admin_copy_and_go_embedding_use_the_one_canonical_report_source():
    root=SOURCE.parents[3]
    dockerfile=(root/'admin_ui/Dockerfile').read_text()
    assert 'COPY cli/internal/prepare8/report.py ./upgrade_prep_report.py' in dockerfile
    embedding=(root/'cli/internal/prepare8/script.go').read_text()
    assert '//go:embed report.py' in embedding and 'var Script string' in embedding
    assert not (root/'admin_ui/backend/upgrade_prep_report.py').exists()


def actual_auth_context():
    import importlib
    import sys
    backend=Path(__file__).resolve().parents[1]/'admin_ui/backend'
    sys.path.insert(0,str(backend))
    try:
        auth=importlib.import_module('auth')
        assert Path(auth.__file__).resolve()==backend/'auth.py'
        return auth.pwd_context
    finally:sys.path.pop(0)


# Generate the fixture with the real current7.x policy, not a hand-authored
# format assumption. No credential verification, reset or account creation.
ACCOUNT_HASH = actual_auth_context().hash('synthetic-fixture-password')


def account_record(**changes):
    return {'username':'fixture','hashed_password':ACCOUNT_HASH,'disabled':False,
            'must_change_password':False,**changes}


@pytest.mark.parametrize('source,reason,state,expected',[
    ({'fixture':account_record()},'accounts_readable','pass',{'accounts':1,'disabled_accounts':0,'password_change_required':0}),
    ({},'accounts_need_review','attention',{'accounts':0,'disabled_accounts':0,'password_change_required':0}),
    ({'fixture':account_record(disabled=True)},'accounts_need_review','attention',{'accounts':1,'disabled_accounts':1,'password_change_required':0}),
    ({'fixture':account_record(must_change_password=True)},'accounts_need_review','attention',{'accounts':1,'disabled_accounts':0,'password_change_required':1}),
    ({'fixture':account_record(hashed_password='synthetic-private-invalid')},'accounts_need_review','attention',None),
    ({'fixture':account_record(username='other-private-name')},'accounts_need_review','attention',None),
    ({'fixture':account_record(disabled='false')},'accounts_need_review','attention',None),
    ([], 'accounts_unavailable','not_observed',None),
])
def test_account_metadata_is_readability_only_and_never_converts_or_echoes_logins(source,reason,state,expected):
    result=report.assess_accounts(source,checked_at=STAMP)
    projected=item(report.build_report({'accounts':result}),'accounts')
    assert projected['reason']==reason and projected['state']==state
    assert projected.get('counts')==expected
    assert ACCOUNT_HASH not in json.dumps(projected) and 'private' not in json.dumps(projected) and 'fixture' not in json.dumps(projected)
    assert report.build_report({'accounts':result})['can_upgrade'] is False


@pytest.mark.parametrize('kind',['valid','malformed','missing','symlink','oversized'])
def test_account_reader_isolated_bounded_and_has_no_bootstrap_side_effects(tmp_path,kind,monkeypatch):
    path=tmp_path/'users.json'
    if kind!='missing':path.write_text(json.dumps({'fixture':account_record()}))
    if kind=='malformed':path.write_text('{synthetic-private-input')
    if kind=='symlink':
        saved=tmp_path/'saved.json';path.rename(saved);path.symlink_to(saved)
    if kind=='oversized':path.write_bytes(b'x'*(256*1024+1))
    def inventory():
        # Bind every file identity field and the exact bytes.
        return {p.name:(identity(p.lstat()),p.read_bytes() if p.is_file() else None) for p in tmp_path.iterdir()}
    before=inventory()
    result=report.observe_accounts(path,checked_at=STAMP)
    projected=item(report.build_report({'accounts':result}),'accounts')
    if kind=='valid':assert projected['reason']=='accounts_readable' and projected['counts']['accounts']==1
    elif kind=='oversized':assert projected['reason']=='input_too_large' and projected['checked_at'] is None
    else:assert projected['reason']=='accounts_unavailable' and projected['state']=='not_observed'
    assert inventory()==before
    assert 'private' not in json.dumps(projected)


def test_account_input_change_does_not_become_a_checked_pass(tmp_path,monkeypatch):
    path=tmp_path/'users.json';path.write_text(json.dumps({'fixture':account_record()}))
    loads=report.json.loads
    def changed(raw,*args,**kwargs):
        value=loads(raw,*args,**kwargs);path.write_text('{}');return value
    monkeypatch.setattr(report.json,'loads',changed)
    result=report._observe_accounts(path,STAMP)
    assert result['state']=='not_checked' and result['reason']=='input_changed' and result['checked_at'] is None


def test_intentionally_disabled_account_does_not_invalidate_an_enabled_existing_login():
    source={'fixture':account_record(),'disabled':account_record(username='disabled',disabled=True)}
    result=report.assess_accounts(source,checked_at=STAMP)
    assert result['reason']=='accounts_readable' and result['state']=='pass'
    assert result['counts']=={'accounts':2,'disabled_accounts':1,'password_change_required':0}


def test_account_reader_consumes_short_regular_file_reads_without_truncating_metadata(tmp_path,monkeypatch):
    path=tmp_path/'users.json';path.write_text(json.dumps({'fixture':account_record()}))
    read=report.os.read
    monkeypatch.setattr(report.os,'read',lambda fd,size:read(fd,min(size,7)))
    assert report._observe_accounts(path,STAMP)['reason']=='accounts_readable'


@pytest.mark.parametrize('counts',[
    {'accounts':0,'disabled_accounts':0,'password_change_required':0},
    {'accounts':1,'disabled_accounts':2,'password_change_required':0},
    {'accounts':1,'disabled_accounts':0,'password_change_required':1},
])
def test_inconsistent_account_pass_observation_cannot_be_projected_as_ready(counts):
    value=report.build_report({'accounts':observed('accounts_readable',counts=counts)})
    assert item(value,'accounts')['state']=='not_observed'


@pytest.mark.parametrize('kind,fields,environment,expected',[
    ('local',{}, {},'not_required'), ('ollama',{}, {},'not_required'),
    ('unsupported',{'api_key':{'literal_present':True}}, {},'unknown'),
    ('openai',{}, {'OPENAI_API_KEY':True},'present'),
    ('openai',{}, {'OPENAI_API_KEY':False},'missing'),
    ('openai',{}, {},'unknown'),
    ('openai',{'api_key':{'literal_present':True}}, {},'present'),
    ('openai',{'api_key_env':{'value':'FIXTURE_KEY'},'api_key':{'literal_present':True}}, {'FIXTURE_KEY':False},'missing'),
    ('openai',{'api_key':{'environment':'FIXTURE_KEY','default_present':True}}, {},'present'),
    ('openai',{'api_key_file':{'file_state':'unknown'}}, {'OPENAI_API_KEY':False},'unknown'),
    ('openai',{'api_key_file':{'file_state':'present'},'api_key_env':{'value':'FIXTURE_KEY'}}, {'FIXTURE_KEY':False},'present'),
    ('google_live',{'use_vertex_ai':{'value':True}}, {'GOOGLE_API_KEY':False},'unknown'),
    ('google_live',{'use_vertex_ai':{'value':True},'credentials_path':{'file_state':'missing'}}, {'GOOGLE_API_KEY':False},'missing'),
    ('google_live',{'credentials_path':{'file_state':'present'}}, {'GOOGLE_API_KEY':False},'present'),
    ('elevenlabs_agent',{'api_key':{'literal_present':True}}, {'ELEVENLABS_AGENT_ID':False},'missing'),
    ('elevenlabs_agent',{'api_key':{'literal_present':True}}, {},'unknown'),
    ('elevenlabs_agent',{'api_key':{'literal_present':True},'agent_id':{'literal_present':True}}, {},'present'),
    ('openai',{'api_key':'synthetic-private-value'}, {'OPENAI_API_KEY':True},'unknown'),
    ('openai',{}, {'OPENAI_API_KEY':1},'unknown'),
])
def test_canonical_credential_presence_rules_are_three_state_without_values(kind,fields,environment,expected):
    before=json.dumps([fields,environment],sort_keys=True)
    result=report.credential_presence(kind,fields,environment)
    assert result==expected
    assert json.dumps([fields,environment],sort_keys=True)==before
    assert result in ('not_required','present','missing','unknown')


@pytest.mark.parametrize('kind',[None,[],{}])
def test_malformed_provider_kind_cannot_escape_fixed_credential_unknown(kind):
    assert report.credential_presence(kind,{}, {})=='unknown'


def test_deleted_google_file_reference_does_not_prove_adc_absent():
    assert report.credential_presence('google_live',{'use_vertex_ai':{'value':True},'credentials_path':None},{'GOOGLE_API_KEY':False})=='unknown'


def test_malformed_file_presence_cannot_escape_fixed_credential_unknown():
    assert report.credential_presence('openai',{'api_key_file':{'file_state':[]}},{'OPENAI_API_KEY':False})=='unknown'


@pytest.mark.parametrize('rounds,salt_size',[(1,0),(29000,16),(1000,32)])
def test_account_format_metadata_accepts_hashes_generated_by_actual_legacy_auth(rounds,salt_size):
    context=actual_auth_context()
    assert context.schemes()==('pbkdf2_sha256',)
    generated=context.handler().using(rounds=rounds,salt_size=salt_size).hash('synthetic-fixture-password')
    result=report.assess_accounts({'fixture':account_record(hashed_password=generated)},checked_at=STAMP)
    assert result['reason']=='accounts_readable'
    assert generated not in json.dumps(result)


def test_account_format_metadata_does_not_accept_an_unsupported_algorithm():
    generated='$2b$12$'+'X'*53
    result=report.assess_accounts({'fixture':account_record(hashed_password=generated)},checked_at=STAMP)
    assert result['reason']=='accounts_need_review'
