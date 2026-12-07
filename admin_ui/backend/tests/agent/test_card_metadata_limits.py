"""Provenance retention never evicts a live approval to make room."""
import time

import pytest

from services import agent_card_recovery as recovery
from .test_card_recovery import waiting, enabled_restart  # noqa: F401


def test_obsolete_origins_are_bounded_and_current_proof_is_retained(chat_site, monkeypatch):
    store, _, person, room = chat_site
    monkeypatch.setattr(recovery, 'LIMIT', 3, raising=False)
    with store.transaction() as db:
        for n in range(12):
            recovery.stamp_in(db, person, room, 'obsolete-'+str(n))
        rows = db.execute('SELECT item FROM chat_card_origins').fetchall()
        assert len(rows) == 3
        assert 'obsolete-11' in {r[0] for r in rows}


def test_pinned_origin_saturation_refuses_without_deleting_live_work(chat_site, monkeypatch):
    store, _, person, room = chat_site
    turn, proof = waiting(chat_site)
    monkeypatch.setattr(recovery, 'LIMIT', 1, raising=False)
    with store.transaction() as db:
        before = [tuple(r) for r in db.execute('SELECT * FROM chat_action_intents')]
        with pytest.raises(OSError, match='approval metadata'):
            recovery.stamp_in(db, person, room, 'new-card')
        assert [tuple(r) for r in db.execute('SELECT * FROM chat_action_intents')] == before
        assert db.execute('SELECT item FROM chat_card_origins').fetchone()[0] == proof['id']


def test_receipt_origins_keep_unexpired_cards_and_expire_naturally(chat_site, monkeypatch):
    store, _, person, room = chat_site
    monkeypatch.setattr(recovery, 'LIMIT', 1, raising=False)
    with store.transaction() as db:
        origin = recovery.stamp_in(db, person, room, 'one')
        proof = recovery.Proof({'action':'apply','id':'one','version':1,'hash':'a'*64}, origin)
        db.execute('INSERT INTO chat_decision_cards(receipt,scope,turn,item,action,version,digest,expires,used) VALUES(?,?,?,?,?,?,?,?,0)',
                   ('receipt-one', origin['scope'], 'synthetic-turn', 'one', 'apply', 1, 'a'*64, int(time.time())+100))
        recovery.stage_origin_in(db, person, room, 'receipt-one', proof)
        with pytest.raises(OSError, match='approval metadata'):
            recovery.stage_origin_in(db, person, room, 'receipt-two', proof)
        db.execute('UPDATE chat_decision_cards SET expires=0')
        recovery.stage_origin_in(db, person, room, 'receipt-two', proof)
        assert db.execute('SELECT receipt FROM chat_card_receipt_origins').fetchall()[0][0] == 'receipt-two'


def test_retired_boot_limit_preserves_signed_highwater(chat_site, monkeypatch):
    from services import chat_call_flow
    store, _, person, _ = chat_site
    monkeypatch.setattr(recovery, 'LIMIT', 3)
    with store.transaction() as db:
        for n in range(12):
            chat_call_flow.observe_boot_in(db, person.channel, person.generation, person.installation_binding,
                                          f'{n:032x}', 100+n, order_ns=1_000_000_000+n)
        assert db.execute('SELECT count(*) FROM chat_retired_boots').fetchone()[0] == 3
        assert db.execute('SELECT timestamp_ns FROM chat_boot_orders').fetchone()[0] == 1_000_000_011
        with pytest.raises(ValueError, match='stale'):
            chat_call_flow.observe_boot_in(db, person.channel, person.generation, person.installation_binding,
                                          '0'*32, 120, order_ns=1_000_000_000)
        assert db.execute('SELECT boot_id FROM chat_call_boots').fetchone()[0] == f'{11:032x}'


def test_legacy_excess_live_origins_drain_without_forced_deletion(chat_site, monkeypatch):
    store, _, person, room = chat_site
    with store.transaction() as db:
        for n in range(3):
            origin=recovery.stamp_in(db, person, room, f'pending-{n}')
            db.execute('INSERT INTO chat_decision_cards(receipt,scope,turn,item,action,version,digest,expires,used) VALUES(?,?,?,?,?,?,?,?,0)',
                (f'receipt-{n}',origin['scope'],'synthetic-turn',f'pending-{n}','apply',1,'a'*64,int(time.time())+100))
        monkeypatch.setattr(recovery, 'LIMIT', 1)
        with pytest.raises(OSError):
            recovery.stamp_in(db, person, room, 'new')
        assert db.execute('SELECT count(*) FROM chat_card_origins').fetchone()[0]==3
        db.execute('UPDATE chat_decision_cards SET expires=0')
        recovery.stamp_in(db, person, room, 'new')
        assert db.execute('SELECT item FROM chat_card_origins').fetchone()[0]=='new'


def test_live_unacknowledged_resume_pins_even_when_lane_disabled(chat_site, monkeypatch):
    store, _, person, room = chat_site
    turn, proof = waiting(chat_site)
    with store.transaction() as db:
        recovery.remember_in(db,turn.turn_id,proof)
        db.execute("UPDATE chat_action_intents SET state='done' WHERE id=?",(proof['id'],))
        db.execute("UPDATE agent_turns SET late_card=NULL WHERE turn_id=?",(turn.turn_id,))
        db.execute('UPDATE agent_install SET enabled=0')
        before=[tuple(r) for r in db.execute('SELECT * FROM agent_resumes')]
        assert before
        monkeypatch.setattr(recovery,'LIMIT',1)
        origin={**proof.origin,'item':'other'}
        with pytest.raises(OSError):
            recovery.remember_in(db,'synthetic-next-turn',recovery.Proof({'id':'other'},origin))
        with pytest.raises(OSError):
            recovery.stamp_in(db,person,room,'other')
        assert [tuple(r) for r in db.execute('SELECT * FROM agent_resumes')]==before
        db.execute("UPDATE agent_turns SET state='finished' WHERE turn_id=?",(turn.turn_id,))
        recovery.remember_in(db,'synthetic-next-turn',recovery.Proof({'id':'other'},origin))
        assert db.execute('SELECT turn_id FROM agent_card_origins').fetchone()[0]=='synthetic-next-turn'
        assert [tuple(r) for r in db.execute('SELECT * FROM agent_resumes')]==before


def test_saturated_final_registration_closes_only_empty_turn_and_preserves_other_owner(chat_site, monkeypatch):
    from api.agent_gateway import _record_card
    from services import agent_turns
    store, _, person, room = chat_site
    owner, proof = waiting(chat_site)
    with store.transaction() as db:
        recovery.remember_in(db,owner.turn_id,proof)
        db.execute("UPDATE agent_turns SET state='finished',late_card=NULL WHERE turn_id=?",(owner.turn_id,))
        db.execute("UPDATE agent_investigations SET state='closed' WHERE id=?",(owner.investigation,))
    later = agent_turns.admit_turn(person,room,'synthetic-delayed-handler').turn
    with store.transaction() as db:
        # An already-running owner resumes while a duplicate late handler holds
        # the same immutable proof. The refusal cannot cancel its draft or ref.
        db.execute("UPDATE agent_turns SET state='awaiting' WHERE turn_id=?",(owner.turn_id,))
        before=[tuple(r) for r in db.execute('SELECT * FROM chat_action_intents')]
        refs=[tuple(r) for r in db.execute('SELECT * FROM agent_action_refs')]
    monkeypatch.setattr(recovery,'LIMIT',1)
    assert _record_card(later,proof,'service.restart',{}) is None
    with store.transaction() as db:
        assert [tuple(r) for r in db.execute('SELECT * FROM chat_action_intents')]==before
        assert [tuple(r) for r in db.execute('SELECT * FROM agent_action_refs')]==refs
        assert db.execute('SELECT state FROM agent_turns WHERE turn_id=?',(later.turn_id,)).fetchone()[0]=='failed'
        assert db.execute('SELECT state FROM agent_turns WHERE turn_id=?',(owner.turn_id,)).fetchone()[0]=='awaiting'


@pytest.mark.asyncio
@pytest.mark.parametrize('terminal',['boot_expired_skipped','finished_lost_ack'])
async def test_terminal_resume_correlation_can_drain_without_deleting_outcome(chat_site,monkeypatch,terminal):
    from services import chat_call_flow, agent_routing
    store,_,person,room=chat_site
    with store.transaction() as db:
        chat_call_flow.observe_boot_in(db,person.channel,person.generation,person.installation_binding,'0'*32,100)
    turn,proof=waiting(chat_site)
    with store.transaction() as db:
        recovery.remember_in(db,turn.turn_id,proof)
        chat_call_flow.observe_boot_in(db,person.channel,person.generation,person.installation_binding,'1'*32,101)
    if terminal=='boot_expired_skipped':
        await agent_routing._resumes()
    else:
        with store.transaction() as db:
            db.execute("UPDATE agent_turns SET state='finished' WHERE turn_id=?",(turn.turn_id,))
            db.execute('UPDATE agent_resumes SET delivered_at=102 WHERE turn_id=?',(turn.turn_id,))
    with store.transaction() as db:
        rows=[tuple(r) for r in db.execute('SELECT * FROM agent_resumes')]
        assert rows
        if terminal=='boot_expired_skipped':
            assert db.execute('SELECT delivered_at FROM agent_resumes').fetchone()[0]==-1
        refs=[tuple(r) for r in db.execute('SELECT * FROM agent_action_refs')]
        monkeypatch.setattr(recovery,'LIMIT',1)
        fresh=recovery.stamp_in(db,person,room,'fresh-after-terminal')
        recovery.remember_in(db,'synthetic-new-turn',recovery.Proof({'id':'fresh-after-terminal'},fresh))
        assert db.execute('SELECT item FROM chat_card_origins').fetchone()[0]=='fresh-after-terminal'
        assert db.execute('SELECT turn_id FROM agent_card_origins').fetchone()[0]=='synthetic-new-turn'
        assert [tuple(r) for r in db.execute('SELECT * FROM agent_resumes')]==rows
        assert [tuple(r) for r in db.execute('SELECT * FROM agent_action_refs')]==refs


@pytest.mark.parametrize('state',['reserved','dispatching','observing','deferred'])
def test_terminal_turn_still_pins_nonterminal_effect_origin(chat_site,monkeypatch,state):
    store,_,person,room=chat_site
    turn,proof=waiting(chat_site,state=state)
    with store.transaction() as db:
        recovery.remember_in(db,turn.turn_id,proof)
        db.execute("UPDATE agent_turns SET state='finished',late_card=NULL WHERE turn_id=?",(turn.turn_id,))
        effects=[tuple(r) for r in db.execute('SELECT * FROM chat_action_intents')]
        resumes=[tuple(r) for r in db.execute('SELECT * FROM agent_resumes')]
        monkeypatch.setattr(recovery,'LIMIT',1)
        with pytest.raises(OSError):
            recovery.stamp_in(db,person,room,'new')
        with pytest.raises(OSError):
            recovery.remember_in(db,'synthetic-new',recovery.Proof({'id':'new'},{**proof.origin,'item':'new'}))
        assert [tuple(r) for r in db.execute('SELECT * FROM chat_action_intents')]==effects
        assert [tuple(r) for r in db.execute('SELECT * FROM agent_resumes')]==resumes
