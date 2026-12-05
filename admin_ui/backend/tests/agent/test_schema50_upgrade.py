"""Upgrade the actual preceding installation layout, including interrupted turns."""
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from services import accounts, agent_client, agent_routing, agent_store
from services import chat_authority, chat_links, chat_memory
from chat.installations import activate, source
from .test_agent_gateway import agent, env

CURRENT_SCHEMA = accounts._SCHEMA_VERSION
SCHEMA49 = Path(__file__).with_name('fixtures') / 'accounts_v49.sql'


@pytest.fixture
def chat_site(tmp_path, monkeypatch):
    root = tmp_path / 'admin'
    root.mkdir(mode=0o700)
    monkeypatch.setenv('AAVA_ADMIN_STATE_DIR', str(root))
    path = root / 'accounts.db'
    with closing(sqlite3.connect(path)) as db:
        db.executescript(SCHEMA49.read_text())
        assert db.execute('PRAGMA user_version').fetchone()[0] == 49
        assert 'intent_status' not in {r[1] for r in db.execute('PRAGMA table_info(agent_turns)')}
    # Keep the genuine preceding layout through admission; upgrade only at startup
    # in each test, after reproducing the pre-upgrade failures.
    monkeypatch.setattr(accounts, '_SCHEMA_VERSION', 49)
    store = accounts.AccountStore()
    activate(store)
    operator = store.create('frontdesk', 'fixture-password', 'admin', ())
    assert chat_links.redeem('telegram', 'desk', chat_links.issue(operator.id, 'telegram')['code'], **source())
    person = chat_authority.resolve('telegram', 'desk', **source())
    return store, operator, person, chat_memory.snapshot(person, 'desk').epoch


def test_prior49_context_and_core_unavailable_fallback_are_deliverable(agent, monkeypatch):
    from services import agent_brief
    async def brief(actor):
        return {'untrusted_deployment_brief': {}}
    monkeypatch.setattr(agent_brief, 'build', brief)
    post, turn, _, _ = agent
    assert post('context', env(turn)).status_code == 503
    payload = env(turn, seq=2, reply_seq=1, kind='final', text='Core is unavailable. Please try again.', evidence_refs=[])
    assert post('reply', payload).status_code == 503
    monkeypatch.setattr(accounts, '_SCHEMA_VERSION', CURRENT_SCHEMA)
    accounts.AccountStore()
    context = post('context', env(turn, seq=3))
    assert context.status_code == 200
    assert context.json()['intent_classifier'] == 1
    payload = env(turn, seq=2, reply_seq=1, kind='final', text='Core is unavailable. Please try again.', evidence_refs=[])
    first = post('reply', {**payload, 'seq':4})
    assert first.status_code == 200 and first.json()['ok']
    assert post('reply', {**payload, 'seq':5}).status_code == 200
    assert agent_store.read('SELECT state FROM agent_turns WHERE turn_id=?', (turn.turn_id,))[0][0] == 'finished'
    assert len(agent_store.read('SELECT * FROM agent_replies WHERE turn_id=?', (turn.turn_id,))) == 1


@pytest.mark.asyncio
async def test_prior49_running_orphan_settles_once_by_regular_timeout(agent, monkeypatch):
    _, turn, _, _ = agent
    with agent_store.store().transaction() as db:
        db.execute("UPDATE agent_turns SET state='running',admitted_at=? WHERE turn_id=?", (agent_routing._now()-221, turn.turn_id))
    before = agent_store.read('SELECT rounds,tool_calls,declared_intent FROM agent_turns WHERE turn_id=?', (turn.turn_id,))[0]
    assert tuple(before) == (0, 0, None)
    cancelled = []
    async def cancel(turn_id, reason):
        cancelled.append((turn_id, reason))
    monkeypatch.setattr(agent_client, 'cancel', cancel)
    with pytest.raises(sqlite3.OperationalError, match='proposal_cursor'):
        await agent_routing._timeouts()
    monkeypatch.setattr(accounts, '_SCHEMA_VERSION', CURRENT_SCHEMA)
    accounts.AccountStore()
    assert tuple(agent_store.read('SELECT rounds,tool_calls,declared_intent FROM agent_turns WHERE turn_id=?', (turn.turn_id,))[0]) == tuple(before)
    await agent_routing._timeouts()
    await agent_routing._timeouts()
    assert agent_store.read('SELECT state FROM agent_turns WHERE turn_id=?', (turn.turn_id,))[0][0] == 'failed'
    replies = agent_store.read('SELECT kind,delivery FROM agent_replies WHERE turn_id=?', (turn.turn_id,))
    assert [tuple(r) for r in replies] == [('notice', 'due')]
    assert cancelled == [(turn.turn_id, 'timeout')]


def test_prior49_schema_data_and_triggers_survive_reopen(chat_site, monkeypatch):
    store, operator, _, _ = chat_site
    with closing(store._connect()) as db:
        preserved = {table: db.execute(f'SELECT * FROM {table}').fetchall() for table in ('accounts','chat_links','schema_migrations')}
    monkeypatch.setattr(accounts, '_SCHEMA_VERSION', CURRENT_SCHEMA)
    accounts.AccountStore()
    with closing(store._connect()) as db:
        for table, rows in preserved.items():
            current = db.execute(f'SELECT * FROM {table}').fetchall()
            assert all(tuple(row) in [tuple(r) for r in current] for row in rows)
        assert db.execute('PRAGMA user_version').fetchone()[0] == CURRENT_SCHEMA
        assert db.execute('SELECT 1 FROM schema_migrations WHERE version=50').fetchone()
        assert {'intent_status','intent_claim','privacy_notice_text'} <= {r[1] for r in db.execute('PRAGMA table_info(agent_turns)')}
        assert 'privacy_notice' in {r[1] for r in db.execute('PRAGMA table_info(agent_replies)')}
        assert db.execute('SELECT proposal_cursor FROM agent_settings').fetchone()[0] == ''
        outcome = db.execute("SELECT sql FROM sqlite_master WHERE name='agent_action_outcome'").fetchone()[0]
        lapsed = db.execute("SELECT sql FROM sqlite_master WHERE name='agent_action_lapsed'").fetchone()[0]
        assert "ELSE 'unknown'" in outcome and "WHEN 'deferred' THEN 1 ELSE 2" in outcome
        assert "'expired',\n                   2" in lapsed
        before = list(db.iterdump())
    accounts.AccountStore()
    with closing(store._connect()) as db:
        assert list(db.iterdump()) == before
        assert db.execute('SELECT username FROM accounts WHERE id=?', (operator.id,)).fetchone()[0] == 'frontdesk'


def test_fresh_install_is_schema50(tmp_path):
    store = accounts.AccountStore(tmp_path / 'fresh.db')
    with closing(store._connect()) as db:
        assert db.execute('PRAGMA user_version').fetchone()[0] == CURRENT_SCHEMA
        assert db.execute('SELECT count(*) FROM schema_migrations WHERE version=50').fetchone()[0] == 1


def test_authentic_prior48_upgrades_to50(tmp_path):
    path = tmp_path / 'prior48.db'
    with closing(sqlite3.connect(path)) as db:
        db.executescript(SCHEMA49.with_name('accounts_v48.sql').read_text())
        assert db.execute('PRAGMA user_version').fetchone()[0] == 48
        assert 'declared_intent' not in {r[1] for r in db.execute('PRAGMA table_info(agent_turns)')}
        binding = db.execute('SELECT install_id FROM bot_install').fetchone()[0]
    store = accounts.AccountStore(path)
    with closing(store._connect()) as db:
        assert db.execute('PRAGMA user_version').fetchone()[0] == CURRENT_SCHEMA
        assert {'declared_intent','intent_status','intent_claim','privacy_notice_text'} <= {r[1] for r in db.execute('PRAGMA table_info(agent_turns)')}
        assert db.execute('SELECT install_id FROM bot_install').fetchone()[0] == binding
        assert db.execute('SELECT 1 FROM schema_migrations WHERE version=50').fetchone()


def test_upgraded49_and_fresh_schema_have_identical_structure(tmp_path):
    prior = tmp_path / 'prior.db'
    with closing(sqlite3.connect(prior)) as db:
        db.executescript(SCHEMA49.read_text())
    upgraded = accounts.AccountStore(prior)
    fresh = accounts.AccountStore(tmp_path / 'fresh.db')

    def structure(store):
        with closing(store._connect()) as db:
            tables = [row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
            # ADD COLUMN may change ordinal position; names and every declared
            # type/constraint/default must agree, including primary-key position.
            columns = {table: {row[1]: tuple(row[2:]) for row in db.execute(f'PRAGMA table_info("{table}")')}
                       for table in tables}
            objects = db.execute("SELECT type,name,tbl_name,sql FROM sqlite_master WHERE type IN ('trigger','index') ORDER BY type,name").fetchall()
            return columns, [tuple(row) for row in objects]

    assert structure(upgraded) == structure(fresh)
