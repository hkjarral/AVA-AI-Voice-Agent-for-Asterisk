"""Removal preserves Core truth and requires acknowledged purge before erasure."""
from contextlib import closing

import pytest

from services import chat_links, optional_migrations


def test_removal_journal_is_not_copy_completion(chat_site):
    store = chat_site[0]
    with store.transaction() as db:
        operation = optional_migrations.begin(db, kind='remove_keep', direction='forward',
            source='harness', destination='removed:kept', install_id='synthetic-install',
            authoritative='harness', manifest_sha256=None, intent={})
        optional_migrations.set_draining(db, operation['id'])
        with pytest.raises(optional_migrations.Conflict):
            optional_migrations.complete(db, operation['id'], optional_migrations.marker(operation))
        optional_migrations.removal_phase(db,operation['id'],'notified')
        optional_migrations.removal_phase(db,operation['id'],'stopped')
        result = optional_migrations.removed(db, operation['id'])
        assert result['authoritative'] == 'removed:kept'
        assert result['state'] == 'completed'
        assert optional_migrations.removed(db, operation['id']) == result


def test_keep_preserves_links_clock_and_pending_core_ttl(chat_site):
    from services import bot_removal
    store = chat_site[0]
    with store.transaction() as db:
        before = dict(db.execute('SELECT * FROM bot_install').fetchone())
        links = [tuple(r) for r in db.execute('SELECT * FROM chat_links')]
        bot_removal.prepare(db, erase=False)
        after = dict(db.execute('SELECT * FROM bot_install').fetchone())
        assert after == before
        assert [tuple(r) for r in db.execute('SELECT * FROM chat_links')] == links
        assert db.execute('SELECT count(*) FROM bot_removal_notices').fetchone()[0] == 1
        bot_removal.prepare(db, erase=False)
        assert db.execute('SELECT count(*) FROM bot_removal_notices').fetchone()[0] == 1


@pytest.mark.parametrize('erase',[False,True])
def test_pending_and_delivered_result_truth_and_leases_survive_both_choices(chat_site,erase):
    from services import bot_removal
    store=chat_site[0]
    with store.transaction() as db:
        for sequence,delivery in enumerate(('due','attempted','sent','uncertain')):
            db.execute("INSERT INTO agent_replies(turn_id,reply_seq,kind,text,created,delivery,handle,receipt,lease) VALUES(?,?,'final','Synthetic retained outcome',1,?,?,?,?)",
                ('a'*32,sequence,delivery,'handle-'+str(sequence),'receipt-'+str(sequence),777))
        before=[tuple(r) for r in db.execute('SELECT * FROM agent_replies ORDER BY reply_seq')]
        bot_removal.prepare(db,erase=erase)
        if erase:bot_removal.erase_core(db,'a'*32)
        assert [tuple(r) for r in db.execute('SELECT * FROM agent_replies ORDER BY reply_seq')]==before


def test_erase_retains_entitlement_clock_and_core_history(chat_site):
    from services import bot_removal
    store = chat_site[0]
    with store.transaction() as db:
        db.execute("UPDATE bot_install SET first_connected_at=123,telegram_token='synthetic-token',license_key='synthetic-key'")
        old_id = db.execute('SELECT install_id FROM bot_install').fetchone()[0]
        db.execute("INSERT INTO assistant_actions(at,channel,kind,result) VALUES('2026-01-01','browser','message','kept')")
        bot_removal.prepare(db, erase=True)
        # Revocation leaves the identity and credentials available until acknowledgement.
        assert db.execute('SELECT telegram_token FROM bot_install').fetchone()[0] == 'synthetic-token'
        bot_removal.erase_core(db)
        row = db.execute('SELECT * FROM bot_install').fetchone()
        assert row['install_id'] != old_id and row['first_connected_at'] == 123
        assert row['telegram_token'] is None and row['license_key'] is None
        assert db.execute('SELECT count(*) FROM chat_links').fetchone()[0] == 0
        assert db.execute('SELECT count(*) FROM assistant_actions').fetchone()[0] == 1
        assert db.execute('SELECT last_step,completed_at FROM bot_setup_state').fetchone()[:] == (None, None)


def test_core_erasure_is_idempotent_across_post_delete_crash(chat_site):
    from services import bot_removal
    store=chat_site[0]
    with store.transaction() as db:
        bot_removal.prepare(db,erase=True,operation_id='a'*32)
        bot_removal.erase_core(db,'a'*32)
        identity=db.execute('SELECT install_id FROM bot_install').fetchone()[0]
    with store.transaction() as db:
        bot_removal.erase_core(db,'a'*32)
        assert db.execute('SELECT install_id FROM bot_install').fetchone()[0]==identity


@pytest.mark.asyncio
async def test_purge_failure_blocks_erase_then_retry_acknowledges_every_batch(chat_site,monkeypatch):
    from services import bot_removal,agent_client
    from unittest.mock import AsyncMock
    store=chat_site[0]
    with store.transaction() as db:
        db.executemany('INSERT INTO bot_removal_purges VALUES(?,0)',[(f'{i:032x}',) for i in range(257)])
    sender=AsyncMock(side_effect=agent_client.AgentUnavailable)
    monkeypatch.setattr(agent_client,'revoke',sender)
    with pytest.raises(RuntimeError,match='not been acknowledged'):await bot_removal.purge(store)
    with store.transaction() as db:
        with pytest.raises(RuntimeError,match='must be acknowledged'):bot_removal.erase_core(db,'a'*32)
    sender.side_effect=None;sender.return_value=(200,{'deleted':{}})
    await bot_removal.purge(store)
    assert [len(call.args[0]) for call in sender.await_args_list]==[256,256,1]
    with closing(store._connect()) as db:
        assert db.execute('SELECT count(*) FROM bot_removal_purges WHERE acknowledged=0').fetchone()[0]==0


def test_return_bell_is_once_per_original_keep_operation(chat_site):
    from services import bot_removal
    store=chat_site[0]
    with store.transaction() as db:
        operation=optional_migrations.begin(db,kind='initialize',direction='forward',source='none',
            destination='/var/lib/ava-bot/harness',install_id='synthetic',authoritative='none',manifest_sha256=None,
            intent={'reinstall_from':'a'*32})
        operation=optional_migrations.complete(db,operation['id'],optional_migrations.marker(operation))
        bot_removal.returned(db,operation);bot_removal.returned(db,operation)
        assert db.execute("SELECT count(*) FROM bot_removal_notices WHERE id=?",('returned:'+'a'*32,)).fetchone()[0]==1


def test_removed_summary_overrides_recent_healthy_heartbeat_and_blocks_secret_handshake(chat_site):
    from services import bot_control
    store=chat_site[0]
    with store.transaction() as db:
        operation=optional_migrations.begin(db,kind='remove_keep',direction='forward',source='harness',
            destination='removed:kept',install_id='synthetic',authoritative='harness',manifest_sha256=None,intent={})
        optional_migrations.removal_phase(db,operation['id'],'notified')
        optional_migrations.removal_phase(db,operation['id'],'stopped')
        optional_migrations.removed(db,operation['id'])
    summary=bot_control.summary()
    assert summary['connection']['status']=='not_installed'
    assert summary['connection']['data_kept'] is True
    assert bot_control.control({'op':'handshake','api_version':2})['channels']=={}


def test_verified_offline_erase_settles_only_captured_installation_and_retains_truth(chat_site):
    from services import agent_turns,bot_removal
    store,_,person,room=chat_site
    turn=agent_turns.admit_turn(person,room,'synthetic-removal-request').turn
    with store.transaction() as db:
        operation=optional_migrations.begin(db,kind='remove_erase',direction='forward',source='harness',
            destination='removed:erased',install_id='synthetic',authoritative='harness',manifest_sha256=None,intent={})
        bot_removal.prepare(db,erase=True,operation_id=operation['id'])
        assert db.execute('SELECT investigation FROM bot_removal_scope').fetchone()[0]==turn.investigation
        db.execute("INSERT INTO agent_revocations VALUES('unrelated',1,NULL)")
        optional_migrations.removal_phase(db,operation['id'],'notified')
        optional_migrations.removal_phase(db,operation['id'],'stopped')
        with pytest.raises(optional_migrations.Conflict):
            optional_migrations.removal_phase(db,operation['id'],'deleted',{'operation_id':'mismatch'})
        receipt={'operation_id':operation['id'],'deleted':[{'path':'0/harness/agent.db','bytes':17}],'verified_at':1}
        operation=optional_migrations.removal_phase(db,operation['id'],'deleted',receipt)
        bot_removal.settle_erased(db,operation)
        assert db.execute('SELECT reason FROM bot_removal_settlements').fetchone()[0]=='erased:'+operation['id']
        assert db.execute('SELECT sent_at FROM agent_revocations WHERE investigation=?',(turn.investigation,)).fetchone()[0] is not None
        assert db.execute("SELECT sent_at FROM agent_revocations WHERE investigation='unrelated'").fetchone()[0] is None
        assert db.execute('SELECT count(*) FROM agent_turns WHERE turn_id=?',(turn.turn_id,)).fetchone()[0]==1
