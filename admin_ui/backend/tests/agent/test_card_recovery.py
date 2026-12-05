"""Synthetic approval recovery: draft waits lapse without altering effect truth."""
import json

import pytest

from services import agent_turns, bot_removal, chat_action_dispatch as dispatch, optional_migrations
from .test_agent_gateway import agent  # noqa: F401


@pytest.fixture(autouse=True)
def enabled_restart(monkeypatch):
    from services import chat_action_settings
    original = chat_action_settings.policy_in
    monkeypatch.setattr(chat_action_settings, 'policy_in',
        lambda db, name: (True, 10) if name == 'service.restart' else original(db, name))


@pytest.fixture
def business_site(chat_site):
    from services import chat_authority, chat_links, chat_memory
    from chat.installations import source
    store, owner, _, _ = chat_site
    with store.transaction() as db:
        db.execute("UPDATE chat_channel_settings SET settings=?,enabled=1,generation=1 WHERE channel='whatsapp'",
                   ('{"mode":"WHATSAPP-BUSINESS"}',))
        db.execute("INSERT INTO chat_installations VALUES('whatsapp','synthetic-business',lower(hex(randomblob(16))),1,1)")
    peer = '12025550100@s.whatsapp.net'
    assert chat_links.redeem('whatsapp', peer, chat_links.issue(owner.id, 'whatsapp')['code'], **source('whatsapp'))
    actor = chat_authority.resolve('whatsapp', peer, **source('whatsapp'))
    return store, owner, actor, chat_memory.snapshot(actor, peer).epoch


def waiting(chat_site, *, state='draft', request_id='synthetic-card-request'):
    store, _, person, room = chat_site
    turn = agent_turns.admit_turn(person, room, request_id).turn
    from services.chat_service_restart import BoundRestart
    proof = dispatch._issue_bound(person, person.external_id, 'service.restart',
        BoundRestart(service='ai_engine', container_id='synthetic', started='2026-01-01T00:00:00Z'))
    assert proof is not None
    with store.transaction() as db:
        db.execute("INSERT INTO agent_action_refs VALUES(?,?,'action','service.restart','{}',0)",
                   (proof['id'], turn.turn_id))
        db.execute("UPDATE chat_action_intents SET state=? WHERE id=?", (state, proof['id']))
        db.execute("UPDATE agent_turns SET state='awaiting',question='synthetic',late_card='synthetic' WHERE turn_id=?", (turn.turn_id,))
        db.execute("UPDATE agent_investigations SET state='awaiting_approval' WHERE id=?", (turn.investigation,))
        db.execute("INSERT INTO agent_queue VALUES(NULL,?,'{}',0)", (room,))
    return turn, proof


@pytest.mark.parametrize('erase', [False, True])
def test_removal_settles_draft_even_when_business_notice_is_skipped(business_site, erase):
    store, _, person, room = business_site
    turn, proof = waiting(business_site)
    with store.transaction() as db:
        op = optional_migrations.begin(db, kind='remove_erase' if erase else 'remove_keep', direction='forward',
            source='harness', destination='removed:erased' if erase else 'removed:kept', install_id='synthetic',
            authoritative='harness', manifest_sha256=None, intent={})
        optional_migrations.set_draining(db, op['id'])
        bot_removal.prepare(db, erase=erase, operation_id=op['id'])
        assert db.execute('SELECT 1 FROM chat_action_intents WHERE id=?', (proof['id'],)).fetchone() is None
        row = db.execute('SELECT state,question,late_card FROM agent_turns WHERE turn_id=?', (turn.turn_id,)).fetchone()
        assert row['state'] in ('failed', 'revoked') and row['question'] is None and row['late_card'] is None
        assert db.execute('SELECT count(*) FROM agent_queue WHERE conversation=?', (room,)).fetchone()[0] == 0
        assert db.execute('SELECT outcome FROM agent_resumes WHERE ref_id=?', (proof['id'],)).fetchone()[0] == 'expired'
        optional_migrations.set_draining(db, op['id'])
        bot_removal.prepare(db, erase=erase, operation_id=op['id'])
        assert db.execute('SELECT count(*) FROM agent_resumes WHERE ref_id=?', (proof['id'],)).fetchone()[0] == 1


@pytest.mark.parametrize('state', ['reserved', 'dispatching', 'observing', 'deferred', 'done'])
def test_removal_keeps_effect_state_and_recovery(chat_site, state):
    store, _, _, _ = chat_site
    turn, proof = waiting(chat_site, state=state)
    with store.transaction() as db:
        before = [tuple(r) for r in db.execute('SELECT * FROM chat_action_intents')]
        resumes = [tuple(r) for r in db.execute('SELECT * FROM agent_resumes')]
        bot_removal.prepare(db, erase=False)
        assert [tuple(r) for r in db.execute('SELECT * FROM chat_action_intents')] == before
        assert [tuple(r) for r in db.execute('SELECT * FROM agent_resumes')] == resumes
        assert db.execute('SELECT state FROM agent_turns WHERE turn_id=?', (turn.turn_id,)).fetchone()[0] == 'awaiting'


def test_removal_only_captured_binding_and_draft_only_turns(chat_site):
    store, _, person, room = chat_site
    turn, proof = waiting(chat_site)
    with store.transaction() as db:
        op = optional_migrations.begin(db, kind='remove_keep', direction='forward', source='harness',
            destination='removed:kept', install_id='synthetic', authoritative='harness', manifest_sha256=None,
            intent={})
        intent = json.loads(op['intent_json'])
        intent['removal_bindings'] = ['unrelated']
        db.execute('UPDATE optional_migrations SET intent_json=? WHERE id=?', (json.dumps(intent), op['id']))
        optional_migrations.set_draining(db, op['id'])
        bot_removal.prepare(db, erase=False, operation_id=op['id'])
        assert db.execute('SELECT state FROM agent_turns WHERE turn_id=?', (turn.turn_id,)).fetchone()[0] == 'awaiting'
        assert db.execute('SELECT state FROM chat_action_intents WHERE id=?', (proof['id'],)).fetchone()[0] == 'draft'
        assert db.execute('SELECT count(*) FROM agent_queue WHERE conversation=?', (room,)).fetchone()[0] == 1


@pytest.mark.parametrize('other_kind,other_state', [('action', 'reserved'), ('action', 'done')])
def test_mixed_work_lapses_draft_but_preserves_effect_and_recovery(chat_site, other_kind, other_state):
    store, _, _, _ = chat_site
    turn, proof = waiting(chat_site)
    with store.transaction() as db:
        if other_kind == 'action':
            columns = [r[1] for r in db.execute('PRAGMA table_info(chat_action_intents)')]
            values = dict(db.execute('SELECT * FROM chat_action_intents WHERE id=?', (proof['id'],)).fetchone())
            values.update(id='a'*32, state=other_state)
            db.execute('INSERT INTO chat_action_intents ('+','.join(columns)+') VALUES ('+','.join('?' for _ in columns)+')',
                       tuple(values[c] for c in columns))
        db.execute('INSERT INTO agent_action_refs VALUES(?,?,?,?,?,0)', ('a'*32, turn.turn_id, other_kind, 'synthetic', '{}'))
        bot_removal.prepare(db, erase=False)
        assert db.execute('SELECT 1 FROM chat_action_intents WHERE id=?', (proof['id'],)).fetchone() is None
        assert db.execute('SELECT state FROM chat_action_intents WHERE id=?', ('a'*32,)).fetchone()[0] == other_state
        assert db.execute('SELECT state FROM agent_turns WHERE turn_id=?', (turn.turn_id,)).fetchone()[0] == 'awaiting'


def test_reservation_winning_write_lock_preserves_wait_and_never_redispatches(chat_site):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    store, _, _, _ = chat_site
    turn, proof = waiting(chat_site)
    reserved, release = Event(), Event()
    def reserve():
        with store.transaction() as db:
            db.execute("UPDATE chat_action_intents SET state='reserved' WHERE id=? AND state='draft'", (proof['id'],))
            reserved.set()
            assert release.wait(5)
    def remove():
        with store.transaction() as db:
            bot_removal.prepare(db, erase=False)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(reserve)
        assert reserved.wait(5)
        second = pool.submit(remove)
        release.set()
        first.result(timeout=5)
        second.result(timeout=5)
    with store.transaction() as db:
        assert db.execute('SELECT state FROM chat_action_intents WHERE id=?', (proof['id'],)).fetchone()[0] == 'reserved'
        assert db.execute('SELECT state FROM agent_turns WHERE turn_id=?', (turn.turn_id,)).fetchone()[0] == 'awaiting'
        assert db.execute('SELECT count(*) FROM agent_resumes WHERE ref_id=?', (proof['id'],)).fetchone()[0] == 0


def test_final_removal_prepare_catches_card_minted_by_a_draining_turn(chat_site):
    store, _, _, _ = chat_site
    turn, proof = waiting(chat_site)
    with store.transaction() as db:
        db.execute("UPDATE agent_turns SET state='running' WHERE turn_id=?", (turn.turn_id,))
        bot_removal.prepare(db, erase=False)
        assert db.execute('SELECT state FROM chat_action_intents WHERE id=?', (proof['id'],)).fetchone()[0] == 'draft'
        # Existing work may return a card after external admission was drained.
        db.execute("UPDATE agent_turns SET state='awaiting' WHERE turn_id=?", (turn.turn_id,))
        bot_removal.prepare(db, erase=False)
        assert db.execute('SELECT 1 FROM chat_action_intents WHERE id=?', (proof['id'],)).fetchone() is None
        assert db.execute('SELECT state FROM agent_turns WHERE turn_id=?', (turn.turn_id,)).fetchone()[0] == 'failed'


def test_repeated_erase_prepare_retains_captured_purge_scope_after_rooms_retire(chat_site):
    store, _, person, room = chat_site
    turn, proof = waiting(chat_site)
    with store.transaction() as db:
        operation = optional_migrations.begin(db, kind='remove_erase', direction='forward', source='harness',
            destination='removed:erased', install_id='synthetic', authoritative='harness', manifest_sha256=None, intent={})
        optional_migrations.set_draining(db, operation['id'])
        bot_removal.prepare(db, erase=True, operation_id=operation['id'])
        assert db.execute('SELECT 1 FROM chat_memory_rooms WHERE epoch=?', (room,)).fetchone() is None
        before = {table: [tuple(r) for r in db.execute('SELECT * FROM '+table)]
                  for table in ('bot_removal_scope', 'bot_removal_purges', 'agent_revocations', 'agent_resumes', 'agent_turns')}
        assert before['bot_removal_scope'] == [(operation['id'], turn.investigation)]
        db.execute('UPDATE bot_removal_purges SET acknowledged=1 WHERE investigation=?', (turn.investigation,))
        before['bot_removal_purges'] = [tuple(r) for r in db.execute('SELECT * FROM bot_removal_purges')]
        optional_migrations.set_draining(db, operation['id'])
        bot_removal.prepare(db, erase=True, operation_id=operation['id'])
        assert {table: [tuple(r) for r in db.execute('SELECT * FROM '+table)] for table in before} == before


def test_core_handler_cannot_register_an_awaiting_card_after_final_removal_settlement(chat_site):
    """A Core handler can outlive the container that sent its signed request."""
    from api.agent_gateway import _record_card
    store, _, _, _ = chat_site
    turn, proof = waiting(chat_site)
    with store.transaction() as db:
        # Pause the accepted handler after minting, before its ref/awaiting commit.
        db.execute('DELETE FROM agent_action_refs WHERE ref_id=?', (proof['id'],))
        db.execute("UPDATE agent_turns SET state='running' WHERE turn_id=?", (turn.turn_id,))
        db.execute("UPDATE agent_investigations SET state='active' WHERE id=?", (turn.investigation,))
        operation = optional_migrations.begin(db, kind='remove_keep', direction='forward', source='harness',
            destination='removed:kept', install_id='synthetic', authoritative='harness', manifest_sha256=None, intent={})
        optional_migrations.set_draining(db, operation['id'])
        bot_removal.prepare(db, erase=False, operation_id=operation['id'])
        # Native/channel drain completed; the package was stopped; final prepare.
        optional_migrations.set_draining(db, operation['id'])
        bot_removal.prepare(db, erase=False, operation_id=operation['id'])
    assert _record_card(turn, proof, 'service.restart', {'service': 'ai_engine'}) is None
    with store.transaction() as db:
        assert db.execute('SELECT state FROM agent_turns WHERE turn_id=?', (turn.turn_id,)).fetchone()[0] != 'awaiting'
        # The ref is retained so the existing lapse trigger records the outcome.
        assert db.execute('SELECT outcome FROM agent_resumes WHERE ref_id=?', (proof['id'],)).fetchone()[0] == 'expired'
        assert db.execute('SELECT 1 FROM chat_action_intents WHERE id=?', (proof['id'],)).fetchone() is None


def test_schema47_upgrade_adds_operation_turn_fence_without_rewriting_data(chat_site):
    from services.accounts import AccountStore
    store, _, _, _ = chat_site
    turn, proof = waiting(chat_site)
    with store.transaction() as db:
        db.execute('DROP TABLE bot_removal_turns')
        db.execute('DROP TABLE bot_removal_fences')
        db.execute('DROP TABLE chat_card_origins')
        db.execute('DROP TABLE agent_card_origins')
        db.execute('DROP TABLE agent_legacy_cards')
        db.execute('DROP TABLE agent_legacy_native_cards')
        db.execute('DROP TABLE chat_boot_orders')
        db.execute('DROP TABLE chat_retired_boots')
        db.execute('DROP TABLE chat_card_receipt_origins')
        db.execute('PRAGMA user_version=47')
        db.execute('DELETE FROM schema_migrations WHERE version=48')
    upgraded = AccountStore()
    with upgraded.transaction() as db:
        from services.accounts import _SCHEMA_VERSION
        assert db.execute('PRAGMA user_version').fetchone()[0] == _SCHEMA_VERSION
        assert db.execute('SELECT count(*) FROM bot_removal_turns').fetchone()[0] == 0
        assert db.execute('SELECT state FROM chat_action_intents WHERE id=?', (proof['id'],)).fetchone()[0] == 'draft'
        assert db.execute('SELECT state FROM agent_turns WHERE turn_id=?', (turn.turn_id,)).fetchone()[0] == 'awaiting'


@pytest.mark.asyncio
async def test_card_ready_before_remove_cannot_repopulate_late_card_or_waiter(chat_site):
    import asyncio
    from services import agent_routing
    store, _, _, _ = chat_site
    turn, proof = waiting(chat_site)
    future = asyncio.get_running_loop().create_future()
    agent_routing._waiters[turn.turn_id] = future
    try:
        with store.transaction() as db:
            op = optional_migrations.begin(db, kind='remove_keep', direction='forward', source='harness',
                destination='removed:kept', install_id='synthetic', authoritative='harness', manifest_sha256=None, intent={})
            optional_migrations.set_draining(db, op['id'])
            bot_removal.prepare(db, erase=False, operation_id=op['id'])
        result = agent_routing.deliver(turn.turn_id, None, agent_routing.Item('card', offer=({'kind':'card'}, proof)))
        assert result == 'withheld' and not future.done()
        with store.transaction() as db:
            assert db.execute('SELECT late_card FROM agent_turns WHERE turn_id=?', (turn.turn_id,)).fetchone()[0] is None
            assert db.execute('SELECT count(*) FROM agent_replies WHERE turn_id=?', (turn.turn_id,)).fetchone()[0] == 0
    finally:
        agent_routing._waiters.pop(turn.turn_id, None)


def test_failed_removal_does_not_fence_a_captured_turn(chat_site):
    from api.agent_gateway import _record_card
    store, _, _, _ = chat_site
    turn, proof = waiting(chat_site)
    with store.transaction() as db:
        db.execute("UPDATE agent_turns SET state='running' WHERE turn_id=?", (turn.turn_id,))
        op = optional_migrations.begin(db, kind='remove_keep', direction='forward', source='harness',
            destination='removed:kept', install_id='synthetic', authoritative='harness', manifest_sha256=None, intent={})
        optional_migrations.set_draining(db, op['id'])
        bot_removal.prepare(db, erase=False, operation_id=op['id'])
        optional_migrations.fail(db, op['id'])
    assert _record_card(turn, proof, 'service.restart', {'service':'ai_engine'}) == proof['id']


def test_signed_action_paused_between_mint_and_record_cannot_reply_after_remove(agent, chat_site, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from types import SimpleNamespace
    import asyncio
    from assistant.tools import actions
    from services.chat_service_restart import BoundRestart
    from .test_agent_gateway import env
    post, turn, person, _ = agent
    store = chat_site[0]
    proof = dispatch._issue_bound(person, person.external_id, 'service.restart',
        BoundRestart(service='ai_engine', container_id='synthetic', started='2026-01-01T00:00:00Z'))
    assert proof
    minted, release = Event(), Event()
    async def paused(*args, **kwargs):
        minted.set()
        assert await asyncio.to_thread(release.wait, 5)
        return ({'kind':'card'}, proof), SimpleNamespace(allowed=True, outcome='ask', reason=None)
    monkeypatch.setattr(actions, 'request_card', paused)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(post, 'action', env(turn, name='service.restart', inputs={'service':'ai_engine'}, declared_intent='action:service.restart'))
        assert minted.wait(5)
        try:
            with store.transaction() as db:
                op = optional_migrations.begin(db, kind='remove_keep', direction='forward', source='harness',
                    destination='removed:kept', install_id='synthetic', authoritative='harness', manifest_sha256=None, intent={})
                optional_migrations.set_draining(db, op['id'])
                bot_removal.prepare(db, erase=False, operation_id=op['id'])
                optional_migrations.set_draining(db, op['id'])
                bot_removal.prepare(db, erase=False, operation_id=op['id'])
        finally:
            release.set()
        response = pending.result(timeout=5)
    assert response.status_code == 409 and 'card' not in response.json()
    with store.transaction() as db:
        assert db.execute('SELECT state,late_card FROM agent_turns WHERE turn_id=?', (turn.turn_id,)).fetchone()[:] == ('failed', None)
        assert db.execute('SELECT outcome FROM agent_resumes WHERE ref_id=?', (proof['id'],)).fetchone()[0] == 'expired'
        assert db.execute('SELECT count(*) FROM agent_replies WHERE turn_id=?', (turn.turn_id,)).fetchone()[0] == 0


def test_new_turn_after_reinstall_is_not_owned_by_previous_removal(chat_site):
    from api.agent_gateway import _record_card
    from services.chat_service_restart import BoundRestart
    store, _, person, room = chat_site
    old, proof = waiting(chat_site)
    with store.transaction() as db:
        op = optional_migrations.begin(db, kind='remove_keep', direction='forward', source='harness',
            destination='removed:kept', install_id='synthetic', authoritative='harness', manifest_sha256=None, intent={})
        optional_migrations.set_draining(db, op['id'])
        bot_removal.prepare(db, erase=False, operation_id=op['id'])
        optional_migrations.removal_phase(db, op['id'], 'notified')
        optional_migrations.removal_phase(db, op['id'], 'stopped')
        optional_migrations.removed(db, op['id'])
        reinstall = optional_migrations.begin(db, kind='initialize', direction='forward', source='removed:kept',
            destination='/var/lib/ava-bot/harness', install_id='synthetic', authoritative='removed:kept', manifest_sha256=None, intent={})
        optional_migrations.complete(db, reinstall['id'], optional_migrations.marker(reinstall))
        optional_migrations.clear_draining(db, op['id'])
    new = agent_turns.admit_turn(person, room, 'synthetic-after-reinstall').turn
    fresh = dispatch._issue_bound(person, person.external_id, 'service.restart',
        BoundRestart(service='ai_engine', container_id='synthetic-new', started='2026-01-01T00:00:00Z'))
    assert fresh
    assert _record_card(new, fresh, 'service.restart', {'service':'ai_engine'}) == fresh['id']
    with store.transaction() as db:
        assert not bot_removal.card_fenced_in(db, new.turn_id)
        assert bot_removal.card_fenced_in(db, old.turn_id)


def test_turn_admitted_between_begin_and_drain_is_captured_without_timestamp_cutoff(chat_site):
    store, _, person, room = chat_site
    with store.transaction() as db:
        op = optional_migrations.begin(db, kind='remove_keep', direction='forward', source='harness',
            destination='removed:kept', install_id='synthetic', authoritative='harness', manifest_sha256=None, intent={})
    turn = agent_turns.admit_turn(person, room, 'synthetic-begin-drain-gap', external_admission=True).turn
    with store.transaction() as db:
        optional_migrations.set_draining(db, op['id'])
        bot_removal.prepare(db, erase=False, operation_id=op['id'])
        assert bot_removal.card_fenced_in(db, turn.turn_id)


def test_already_popped_queue_request_cannot_admit_after_removal_capture(chat_site):
    store, _, person, room = chat_site
    with store.transaction() as db:
        db.execute("INSERT INTO agent_queue VALUES(NULL,?,'{}',0)", (room,))
        # Queue maintenance has removed its row and is paused before admit_turn.
        db.execute('DELETE FROM agent_queue WHERE conversation=?', (room,))
        op = optional_migrations.begin(db, kind='remove_keep', direction='forward', source='harness',
            destination='removed:kept', install_id='synthetic', authoritative='harness', manifest_sha256=None, intent={})
        optional_migrations.set_draining(db, op['id'])
    with pytest.raises(agent_turns.Stale):
        agent_turns.admit_turn(person, room, 'synthetic-popped-before-drain', external_admission=False)


@pytest.mark.parametrize('erase', [False, True])
def test_legacy_notified_removal_captures_at_resume_even_after_erase_retired_rooms(chat_site, erase):
    store, _, person, room = chat_site
    turn, proof = waiting(chat_site)
    with store.transaction() as db:
        op = optional_migrations.begin(db, kind='remove_erase' if erase else 'remove_keep', direction='forward', source='harness',
            destination='removed:erased' if erase else 'removed:kept', install_id='synthetic', authoritative='harness', manifest_sha256=None, intent={})
        # Original schema47 prepare captured erase investigations, then retired rooms/links.
        if erase:
            db.execute('INSERT INTO bot_removal_scope VALUES(?,?)', (op['id'], turn.investigation))
            db.execute('DELETE FROM chat_links WHERE id=?', (person.link_id,))
            db.execute('DELETE FROM chat_memory_rooms WHERE epoch=?', (room,))
        db.execute('UPDATE agent_install SET draining=1,draining_operation_id=?', (op['id'],))
        optional_migrations.removal_phase(db, op['id'], 'notified')
        assert not bot_removal.card_fenced_in(db, turn.turn_id)
        # The resumed installer reestablishes drain before final prepare.
        optional_migrations.set_draining(db, op['id'])
        assert bot_removal.card_fenced_in(db, turn.turn_id)
        captured = [tuple(r) for r in db.execute('SELECT * FROM bot_removal_turns')]
        optional_migrations.set_draining(db, op['id'])
        assert [tuple(r) for r in db.execute('SELECT * FROM bot_removal_turns')] == captured
        assert db.execute('SELECT count(*) FROM bot_removal_fences WHERE operation_id=?', (op['id'],)).fetchone()[0] == 1
