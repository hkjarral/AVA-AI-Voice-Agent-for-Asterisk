"""Installer journal owns operation identity and the admission-only drain."""
import sqlite3

import pytest

from services import optional_migrations


@pytest.fixture
def journal():
    db = sqlite3.connect(':memory:')
    db.row_factory = sqlite3.Row
    db.execute('CREATE TABLE agent_install(id INTEGER PRIMARY KEY, enabled INTEGER DEFAULT 0)')
    db.execute('INSERT INTO agent_install(id) VALUES(1)')
    optional_migrations.migrate(db)
    yield db
    db.close()


def begin(db, **overrides):
    values = dict(kind='migrate', direction='forward', source='legacy:fixture_agent_private',
                  destination='/var/lib/ava-bot/harness', install_id='synthetic-install',
                  authoritative='legacy:fixture_agent_private', manifest_sha256='a' * 64,
                  intent={'bot': {'installed': True, 'running': True, 'disabled': False},
                          'agent': {'installed': True, 'running': True, 'disabled': False},
                          'AVA_AGENT_ENABLED': 'true', 'tools_enabled': True})
    requested=values | overrides
    digest=requested['manifest_sha256']
    operation=optional_migrations.begin(db, **(requested | {'manifest_sha256':None}))
    return optional_migrations.bind_manifest(db,operation['id'],digest) if digest is not None else operation


def test_additive_migration_is_idempotent_and_drain_defaults_off(journal):
    optional_migrations.migrate(journal)
    row = journal.execute('SELECT enabled,draining,draining_operation_id FROM agent_install').fetchone()
    assert tuple(row) == (0, 0, None)
    columns = {row[1] for row in journal.execute('PRAGMA table_info(optional_migrations)')}
    assert {'id', 'kind', 'direction', 'epoch', 'source', 'destination', 'install_id',
            'authoritative', 'manifest_sha256', 'intent_json', 'state', 'started_at',
            'completed_at', 'displaced_path'} <= columns


def test_one_open_operation_and_monotonic_epoch(journal):
    first = begin(journal)
    assert first['state'] == 'started' and first['epoch'] == 1
    with pytest.raises(optional_migrations.Conflict):
        begin(journal)
    optional_migrations.fail(journal, first['id'])
    second = begin(journal)
    assert second['epoch'] == 2 and second['id'] != first['id']


def test_completion_requires_every_started_identity_field(journal):
    operation = begin(journal)
    marker = optional_migrations.marker(operation)
    optional_migrations.publishing(journal, operation['id'], '/var/lib/ava-bot/harness.displaced.1')
    for field in marker:
        wrong = marker | {field: 'stale'}
        with pytest.raises(optional_migrations.Conflict):
            optional_migrations.complete(journal, operation['id'], wrong)
    completed = optional_migrations.complete(journal, operation['id'], marker)
    assert completed['state'] == 'completed'
    assert completed['authoritative'] == 'harness' and completed['completed_at'] > 0
    assert optional_migrations.complete(journal, operation['id'], marker) == completed


def test_older_marker_never_reidentifies_current_operation(journal):
    old = begin(journal)
    old_marker = optional_migrations.marker(old)
    optional_migrations.complete(journal, old['id'], old_marker)
    new = begin(journal)
    with pytest.raises(optional_migrations.Conflict):
        optional_migrations.complete(journal, new['id'], old_marker)
    current = optional_migrations.get(journal, new['id'])
    assert current['id'] == new['id'] and current['state'] == 'started'
    assert current['authoritative'] != 'harness'


def test_drain_is_owned_persists_open_operation_and_clears_terminal(journal):
    operation = begin(journal, direction='back', source='/var/lib/ava-bot/harness',
                      destination='legacy:fixture_agent_private_r1', authoritative='harness')
    optional_migrations.set_draining(journal, operation['id'])
    optional_migrations.recover_draining(journal)
    assert journal.execute('SELECT draining FROM agent_install').fetchone()[0] == 1
    with pytest.raises(optional_migrations.Conflict):
        optional_migrations.clear_draining(journal, 'different-operation')
    optional_migrations.fail(journal, operation['id'])
    optional_migrations.recover_draining(journal)
    assert tuple(journal.execute('SELECT draining,draining_operation_id FROM agent_install').fetchone()) == (0, None)


def test_previous_schema_gains_journal_without_rewriting_operator_state(chat_site):
    from services.accounts import AccountStore, _SCHEMA_VERSION
    store = chat_site[0]
    with store.transaction() as db:
        db.execute('DROP TABLE optional_migrations')
        db.execute('ALTER TABLE agent_install DROP COLUMN draining')
        db.execute('ALTER TABLE agent_install DROP COLUMN draining_operation_id')
        db.execute('UPDATE agent_install SET generation=17,enabled=1')
        db.execute('PRAGMA user_version=45')
    AccountStore()
    with store.transaction() as db:
        assert db.execute('PRAGMA user_version').fetchone()[0] == _SCHEMA_VERSION == 47
        assert tuple(db.execute('SELECT generation,enabled,draining,draining_operation_id FROM agent_install').fetchone()) == (17, 1, 0, None)
        operation = begin(db)
        optional_migrations.set_draining(db, operation['id'])
    AccountStore()  # Core restart never silently clears an open operation's drain.
    with store.transaction() as db:
        assert tuple(db.execute('SELECT draining,draining_operation_id FROM agent_install').fetchone()) == (1, operation['id'])


def test_drain_and_external_admission_serialize_on_core_write_transaction(chat_site, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import contextmanager
    import threading
    from services import agent_store, agent_turns
    from services.accounts import AccountStore
    store, _, person, room = chat_site
    monkeypatch.setattr(agent_store, 'store', lambda: store)
    entering_admission = threading.Event()
    original_transaction = AccountStore.transaction
    @contextmanager
    def watched_transaction(self):
        if threading.current_thread().name.startswith('drain-proof'):
            entering_admission.set()
        with original_transaction(self) as db:
            yield db
    monkeypatch.setattr(AccountStore, 'transaction', watched_transaction)
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix='drain-proof') as pool:
        with store.transaction() as db:
            operation = begin(db)
            optional_migrations.set_draining(db, operation['id'])
            future = pool.submit(agent_turns.admit_turn, person, room, 'after-drain', external_admission=True)
            assert entering_admission.wait(timeout=2)
            assert not future.done(), 'admission must wait for the drain writer to commit'
        with pytest.raises(agent_turns.Stale):
            future.result(timeout=3)
    assert not agent_store.read("SELECT 1 FROM agent_turns WHERE request_id='after-drain'")
    # In the reverse order the existing turn survives the drain unchanged.
    with store.transaction() as db:
        optional_migrations.clear_draining(db, operation['id'])
    admitted = agent_turns.admit_turn(person, room, 'before-drain', external_admission=True)
    with store.transaction() as db:
        optional_migrations.set_draining(db, operation['id'])
    assert agent_store.read('SELECT state FROM agent_turns WHERE turn_id=?', (admitted.turn.turn_id,))[0][0] == 'admitted'


def test_migration_hash_binds_exactly_once_before_marker_and_publication(journal):
    operation = begin(journal, manifest_sha256=None)
    bound = optional_migrations.bind_manifest(journal, operation['id'], 'b' * 64)
    assert bound['manifest_sha256'] == 'b' * 64
    assert all(bound[key] == operation[key] for key in ('id','kind','direction','epoch','source','destination','install_id'))
    with pytest.raises(optional_migrations.Conflict):
        optional_migrations.bind_manifest(journal, operation['id'], 'b' * 64)
    optional_migrations.publishing(journal, operation['id'], '/displaced')
    with pytest.raises(optional_migrations.Conflict):
        optional_migrations.bind_manifest(journal, operation['id'], 'c' * 64)
    optional_migrations.fail(journal, operation['id'])
    init = begin(journal, kind='initialize', manifest_sha256=None)
    with pytest.raises(optional_migrations.Conflict):
        optional_migrations.bind_manifest(journal, init['id'], 'b' * 64)


def test_started_identity_and_bound_hash_are_immutable_even_to_sql_callers(journal):
    operation=begin(journal)
    for field,value in [('epoch',99),('source','changed'),('manifest_sha256','c'*64)]:
        with pytest.raises(sqlite3.IntegrityError):
            journal.execute(f'UPDATE optional_migrations SET {field}=? WHERE id=?',(value,operation['id']))


def test_fresh_cli_process_readiness_needs_no_engine_cache_or_tools(chat_site,tmp_path):
    import json
    import os
    from pathlib import Path
    import subprocess
    import sys
    import time
    store=chat_site[0];now=time.time()
    with store.transaction() as db:
        db.execute("UPDATE agent_install SET generation=2,health='bootstrapped',api_version=1,last_seen_at=?",(now,))
        db.execute('UPDATE bot_install SET last_seen_at=?',(now,))
    source=tmp_path/'modules';source.mkdir()
    (source/'sitecustomize.py').write_text('import sys\nfrom types import ModuleType\n'
        'm=ModuleType("services.assistant_models");m.agent_enabled=lambda:False;sys.modules[m.__name__]=m\n')
    repo=Path(__file__).resolve().parents[4]
    env={**os.environ,'PYTHONPATH':os.pathsep.join([str(source),str(repo/'admin_ui/backend'),str(repo)]),
         'AVA_AGENT_PEER_IP':'172.31.248.3'}
    intent={'bot':{'disabled':False},'agent':{'installed':True},'AVA_AGENT_ENABLED':'true','tools_enabled':False}
    result=subprocess.run([sys.executable,'-m','services.optional_migrations'],
        input=json.dumps({'action':'readiness','intent':intent,'after_generation':1,'started_at':now-1}),
        env=env,text=True,capture_output=True,timeout=10,check=True)
    assert json.loads(result.stdout)=={'state':0}
