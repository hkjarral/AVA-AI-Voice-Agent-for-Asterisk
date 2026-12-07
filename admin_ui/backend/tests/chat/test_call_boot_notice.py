"""Restart refusals use the authorized, once-attempted outcome publisher."""
from types import SimpleNamespace
import time
import pytest
from .test_call_native_controls import call_card
from .test_apply import people, signed
from services import chat_action_dispatch as dispatch, chat_call_flow

REFUSAL = 'The bot restarted. Review the call draft again before approving.'

def _restart(call_card, monkeypatch):
    from src.core import oneshot_jobs as jobs
    store, owner, _, job, _, _, proof = call_card
    job.update(state='approved', claimed=None)
    def reset(binding):
        assert binding == job['binding']
        job.update(state='draft', version=job['version'] + 1)
    monkeypatch.setattr(jobs, 'reset_unclaimed', reset)
    with store.transaction() as db:
        db.execute("UPDATE chat_action_intents SET state='dispatching' WHERE id=?", (proof['id'],))
        chat_call_flow.observe_boot_in(db, owner.channel, owner.generation, owner.installation_binding, '9'*32, int(time.time()))
    return store, owner, job, proof

def _cmd(owner, **kwargs):
    return SimpleNamespace(channel=owner.channel, generation=owner.generation, installation_binding=owner.installation_binding, **kwargs)

def test_restart_refusal_is_once_outcome_accepted_by_real_package_decoder(call_card, monkeypatch):
    store, owner, job, proof = _restart(call_card, monkeypatch)
    with store.transaction() as db:
        assert dispatch.notice_items(db, _cmd(owner)) == [{'handle': proof['id'], 'state': 'due'}]
        wrong = _cmd(owner)
        wrong.installation_binding = 'f' * 64
        assert dispatch.notice_items(db, wrong) == []
        claim = dispatch.notice_exchange(db, store, _cmd(owner, op='claim', handle=proof['id']))
        attempt = dispatch.notice_exchange(db, store, _cmd(owner, op='attempt', receipt=claim['receipt']))
        assert attempt['destination'] == owner.external_id
        assert attempt['destination_kind'] == 'direct'
        assert ['Status', REFUSAL] in attempt['card']['fields']
        assert len(attempt['card']['fields']) == 2
        assert job['job_id'] not in str(attempt['card'])
        assert 'call review' not in str(attempt['card'])
        assert attempt['card']['buttons'] == []
        dispatch.notice_exchange(db, store, _cmd(owner, op='finish', receipt=claim['receipt'], outcome='sent'))
        chat_call_flow.observe_boot_in(db, owner.channel, owner.generation, owner.installation_binding, '9'*32, int(time.time()))
        assert dispatch.notice_items(db, _cmd(owner)) == []
        assert db.execute('SELECT notice FROM chat_action_intents WHERE id=?', (proof['id'],)).fetchone()[0] == 'sent'
        chat_call_flow.observe_boot_in(db, owner.channel, owner.generation, owner.installation_binding, '8'*32, int(time.time()))
        assert dispatch.notice_items(db, _cmd(owner)) == []

@pytest.mark.parametrize('attempted', [False, True])
def test_restart_notice_lease_recovers_without_replaying_an_attempt(call_card, monkeypatch, attempted):
    store, owner, _, proof = _restart(call_card, monkeypatch)
    with store.transaction() as db:
        claim = dispatch.notice_exchange(db, store, _cmd(owner, op='claim', handle=proof['id']))
        if attempted:
            dispatch.notice_exchange(db, store, _cmd(owner, op='attempt', receipt=claim['receipt']))
        db.execute('UPDATE chat_action_intents SET lease=0 WHERE id=?', (proof['id'],))
        due = dispatch.notice_items(db, _cmd(owner))
        assert due == ([] if attempted else [{'handle': proof['id'], 'state': 'due'}])
        state = db.execute('SELECT notice FROM chat_action_intents WHERE id=?', (proof['id'],)).fetchone()[0]
        assert state == ('uncertain' if attempted else 'due')

def test_restart_notice_rechecks_destination_before_native_attempt(call_card, monkeypatch):
    store, owner, _, proof = _restart(call_card, monkeypatch)
    with store.transaction() as db:
        claim = dispatch.notice_exchange(db, store, _cmd(owner, op='claim', handle=proof['id']))
        db.execute('DELETE FROM chat_links WHERE id=?', (owner.link_id,))
        assert dispatch.notice_exchange(db, store, _cmd(owner, op='attempt', receipt=claim['receipt'])) == {'state': 'held'}
        assert db.execute('SELECT notice FROM chat_action_intents WHERE id=?', (proof['id'],)).fetchone()[0] == 'withheld'

@pytest.mark.parametrize('change', ['expired', 'binding', 'claimed'])
def test_restart_outcome_never_offers_an_ineligible_draft(call_card, monkeypatch, change):
    store, owner, job, proof = _restart(call_card, monkeypatch)
    if change == 'expired':
        job['expires'] = 0
    elif change == 'binding':
        job['binding'] = 'f' * 64
    else:
        job.update(state='dispatching', claimed=100)
    with store.transaction() as db:
        row = db.execute('SELECT * FROM chat_action_intents WHERE id=?', (proof['id'],)).fetchone()
        card = chat_call_flow.result_for_intent(row, owner)
        assert 'call review' not in str(card)


def test_restart_old_approval_tap_cannot_authorize_a_call(call_card, monkeypatch, signed):
    from .test_apply import wire
    from src.core import oneshot_jobs as jobs
    store, owner, job, proof = _restart(call_card, monkeypatch)
    def unexpected(*args, **kwargs):
        pytest.fail('old approval must not execute or approve a call')
    monkeypatch.setattr(jobs, 'authorize', unexpected)
    response = signed('/internal/chat/proposal-decision', {
        **wire(owner), 'action': 'confirm', 'native': 'call-native', 'proof': proof,
    })
    assert response.status_code == 200
    assert job['state'] == 'draft' and job['claimed'] is None


def test_never_approved_draft_closes_old_card_without_refusal_or_notice(call_card, monkeypatch):
    from src.core import oneshot_jobs as jobs
    store, owner, _, job, _, _, proof = call_card
    resets = []
    monkeypatch.setattr(jobs, 'reset_unclaimed', resets.append)
    with store.transaction() as db:
        before = dict(db.execute('SELECT * FROM chat_action_intents WHERE id=?', (proof['id'],)).fetchone())
        for receipt, scope, version, digest in (
            ('newer-receipt', before['scope'], before['version'] + 1, before['digest']),
            ('other-digest', before['scope'], before['version'], 'e' * 64),
            ('other-scope', 'f' * 64, before['version'], before['digest']),
        ):
            db.execute("INSERT INTO chat_decision_cards VALUES(?,?,'synthetic-turn','confirm',?,?,?,?,?,0)",
                       (receipt, scope, proof['id'], version, digest, int(time.time()) + 600, receipt))
        outsiders = [tuple(row) for row in db.execute("SELECT * FROM chat_decision_cards WHERE receipt IN ('newer-receipt','other-digest','other-scope') ORDER BY receipt")]
        chat_call_flow.observe_boot_in(db, owner.channel, owner.generation, owner.installation_binding, '9'*32, int(time.time()))
        after = dict(db.execute('SELECT * FROM chat_action_intents WHERE id=?', (proof['id'],)).fetchone())
        assert after == before
        assert after['state'] == 'draft' and after['notice'] is None
        assert db.execute('SELECT used,expires FROM chat_decision_cards WHERE item=?', (proof['id'],)).fetchone()[:] == (1, 0)
        assert dispatch.notice_items(db, _cmd(owner)) == []
        assert resets == [job['binding']]
        assert [tuple(row) for row in db.execute("SELECT * FROM chat_decision_cards WHERE receipt IN ('newer-receipt','other-digest','other-scope') ORDER BY receipt")] == outsiders


def test_silently_closed_draft_can_be_reviewed_again_after_job_epoch_changes(call_card, monkeypatch):
    from src.core import oneshot_jobs as jobs
    store, owner, _, job, _, _, proof = call_card
    def reset(binding):
        assert binding == job['binding']
        job.update(version=job['version'] + 1, content_hash='c' * 64)
    monkeypatch.setattr(jobs, 'reset_unclaimed', reset)
    with store.transaction() as db:
        chat_call_flow.observe_boot_in(db, owner.channel, owner.generation, owner.installation_binding, '9'*32, int(time.time()))
        assert db.execute('SELECT state,notice FROM chat_action_intents WHERE id=?', (proof['id'],)).fetchone()[:] == ('draft', None)
    card, fresh = chat_call_flow.review_existing(owner, owner.external_id, f'call review {job["job_id"]}')
    assert fresh and fresh['id'] != proof['id']
    assert card['card']['kind'] == 'action_review'
    assert 'Version' not in dict(card['card']['fields'])
    # The compact card hides technical revisions; its durable proof still
    # authorizes exactly the new job version/hash after the boot fence.
    from services.chat_actions import ACTIONS
    with store.transaction() as db:
        payload = db.execute('SELECT payload FROM chat_action_intents WHERE id=?', (fresh['id'],)).fetchone()[0]
    bound = dispatch._stored_inputs(ACTIONS['call.place'], payload)
    assert bound.version == job['version'] == 2
    assert bound.content_hash == job['content_hash'] == 'c' * 64
    assert job['state'] == 'draft' and job.get('claimed') is None
