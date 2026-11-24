import sqlite3

import pytest

from services import assistant_actions as actions
from services.accounts import AccountStore


@pytest.fixture
def activity(tmp_path, monkeypatch):
    state = tmp_path / 'private'
    state.mkdir(mode=0o700)
    monkeypatch.setenv('AAVA_ADMIN_STATE_DIR',str(state))
    store = AccountStore()
    person = store.create('fixture-person','fixture-password','viewer')
    return store, person


def test_default_activity_persists_metadata_only_and_bounds_its_history(activity, monkeypatch):
    store, person = activity
    monkeypatch.setattr(actions, 'MAX_ACTIONS', 2)
    for _ in range(3):
        actions.record(account_id=person.id,channel='telegram',kind='message',result='completed',message_text='private fixture body')
    result = actions.recent(limit=1)
    assert len(result['actions']) == 1 and result['next_before'] == result['actions'][0]['id']
    assert result['actions'][0]['actor'] == person.username and result['actions'][0]['message_text'] is None
    with sqlite3.connect(store.path) as db:
        assert db.execute('SELECT COUNT(*),COUNT(message_text) FROM assistant_actions').fetchone() == (2,0)


def test_troubleshooting_never_captures_unlinked_text_or_link_codes(activity):
    store, person = activity
    actions.set_capture(True, expected=False, actor='fixture-admin')
    actions.record(account_id=None,channel='telegram',kind='message',result='unlinked',message_text='anonymous secret')
    actions.record(account_id=person.id,channel='telegram',kind='message',result='completed',message_text='A synthetic scheduling question')
    rows = actions.recent()['actions']
    assert rows[0]['message_text'] == 'A synthetic scheduling question' and rows[1]['message_text'] is None
    with pytest.raises(ValueError):
        actions.record(account_id=person.id,channel='telegram',kind='issue-code',result='completed',message_text='private')
    with pytest.raises(actions.SettingChanged):
        actions.set_capture(False, expected=False, actor='fixture-admin')
    actions.set_capture(False, expected=True, actor='fixture-admin')
    assert actions.recent()['actions'][0]['message_text'] is None


def test_upgrade_of_an_existing_v14_account_store_creates_activity_once(activity):
    store, person = activity
    with sqlite3.connect(store.path) as db:
        db.execute('DROP TABLE assistant_actions')
        db.execute('DROP TABLE assistant_activity_settings')
        db.execute('DELETE FROM schema_migrations WHERE version=15')
        db.execute('PRAGMA user_version=14')
    assert AccountStore(store.path).get(person.id).username == person.username
    with sqlite3.connect(store.path) as db:
        assert db.execute('PRAGMA user_version').fetchone() == (15,)
        assert db.execute('SELECT COUNT(*) FROM assistant_actions').fetchone() == (0,)


def test_activity_links_real_history_record_uuid_and_never_keeps_link_code(activity, tmp_path, monkeypatch):
    _, person = activity
    history = tmp_path/'history.sqlite'
    monkeypatch.setenv('CALL_HISTORY_DB_PATH', str(history))
    with sqlite3.connect(history) as db:
        db.execute('CREATE TABLE call_records(call_id, id, start_time)')
        db.execute('INSERT INTO call_records VALUES(?,?,?)',('ari.123','db-uuid','2026-11-20'))
    actions.set_capture(True, expected=False, actor='fixture')
    actions.record(account_id=person.id, channel='telegram', kind='message', result='completed', call_id='ari.123', message_text='avl_1234567890123456789012')
    row = actions.recent()['actions'][0]
    assert row['record_id'] == 'db-uuid' and row['message_text'] is None
