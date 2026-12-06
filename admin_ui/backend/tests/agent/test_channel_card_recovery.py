"""Only cards attributed to a verified previous channel boot close."""
import pytest

from services import chat_call_flow, bot_removal, agent_turns
from .test_card_recovery import enabled_restart, waiting, business_site
from chat.test_apply import signed  # noqa: F401


def heartbeat(site, boot, now=100, *, binding=None, generation=None):
    store, _, person, _ = site
    with store.transaction() as db:
        chat_call_flow.observe_boot_in(db, person.channel, person.generation if generation is None else generation,
            person.installation_binding if binding is None else binding, boot, now)


def test_verified_changed_boot_lapses_old_draft_and_frees_next_request(chat_site):
    store, _, _, room = chat_site
    heartbeat(chat_site, '0'*32)
    turn, proof = waiting(chat_site)
    heartbeat(chat_site, '1'*32, 101)
    with store.transaction() as db:
        assert db.execute('SELECT state,late_card FROM agent_turns WHERE turn_id=?', (turn.turn_id,)).fetchone()[:] == ('failed', None)
        assert db.execute('SELECT 1 FROM chat_action_intents WHERE id=?', (proof['id'],)).fetchone() is None
        assert db.execute('SELECT outcome FROM agent_resumes WHERE ref_id=?', (proof['id'],)).fetchone()[0] == 'expired'
    fresh, card = waiting(chat_site, request_id='synthetic-newboot')
    heartbeat(chat_site, '1'*32, 102)
    with store.transaction() as db:
        assert db.execute('SELECT state FROM chat_action_intents WHERE id=?', (card['id'],)).fetchone()[0] == 'draft'
        assert db.execute('SELECT state FROM agent_turns WHERE turn_id=?', (fresh.turn_id,)).fetchone()[0] == 'awaiting'
        assert db.execute('SELECT count(*) FROM agent_resumes WHERE ref_id=?', (proof['id'],)).fetchone()[0] == 1


def test_harness_generation_and_unrelated_channel_binding_do_not_close_cards(chat_site):
    store, _, person, _ = chat_site
    heartbeat(chat_site, '0'*32)
    turn, proof = waiting(chat_site)
    with store.transaction() as db:
        db.execute('UPDATE agent_install SET generation=generation+1')
    heartbeat(chat_site, '0'*32, 101)
    heartbeat(chat_site, '1'*32, 102, binding='unrelated')
    heartbeat(chat_site, '1'*32, 103, generation=person.generation+1)
    with store.transaction() as db:
        assert db.execute('SELECT state FROM agent_turns WHERE turn_id=?', (turn.turn_id,)).fetchone()[0] == 'awaiting'
        assert db.execute('SELECT state FROM chat_action_intents WHERE id=?', (proof['id'],)).fetchone()[0] == 'draft'


def test_missing_legacy_boot_evidence_never_claims_previous_boot(chat_site):
    store, _, _, _ = chat_site
    turn, proof = waiting(chat_site)
    heartbeat(chat_site, '0'*32)
    heartbeat(chat_site, '1'*32, 101)
    with store.transaction() as db:
        assert db.execute('SELECT state FROM agent_turns WHERE turn_id=?', (turn.turn_id,)).fetchone()[0] == 'awaiting'
        assert db.execute('SELECT state FROM chat_action_intents WHERE id=?', (proof['id'],)).fetchone()[0] == 'draft'


@pytest.mark.parametrize('state', ['reserved', 'dispatching', 'observing', 'deferred', 'done'])
def test_boot_change_preserves_effect_and_recovery_truth(chat_site, state):
    store = chat_site[0]
    heartbeat(chat_site, '0'*32)
    turn, proof = waiting(chat_site, state=state)
    with store.transaction() as db:
        intents = [tuple(r) for r in db.execute('SELECT * FROM chat_action_intents')]
        resumes = [tuple(r) for r in db.execute('SELECT * FROM agent_resumes')]
    heartbeat(chat_site, '1'*32, 101)
    with store.transaction() as db:
        assert [tuple(r) for r in db.execute('SELECT * FROM chat_action_intents')] == intents
        assert [tuple(r) for r in db.execute('SELECT * FROM agent_resumes')] == resumes
        assert db.execute('SELECT state FROM agent_turns WHERE turn_id=?', (turn.turn_id,)).fetchone()[0] == 'awaiting'


@pytest.fixture
def proposal(chat_site, monkeypatch):
    from assistant import proposals
    from services import agent_files
    monkeypatch.setattr(proposals,'current_revision',lambda target:0)
    monkeypatch.setattr(agent_files,'_context',lambda:({},()))
    return proposals.create('agent_update','agent:synthetic',
        [{'path':'greeting','before':'Hello','after':'Welcome'}],{'greeting':'Synthetic fixture'},
        'Synthetic greeting',requested_by=chat_site[1],requested_via='telegram')


def proposal_card(site, turn, item, native='synthetic-proposal-native'):
    from api.agent_gateway import _record_card
    from services import chat_approval
    store,_,person,_=site
    offer=chat_approval._offer(person,item,True,person.external_id)
    assert offer
    assert _record_card(turn,offer[1],'proposal.apply',{'id':item['id']})==item['id']
    with store.transaction() as db:
        token=chat_approval._advance(db,chat_approval._scope(person,person.external_id),person.link_id,person.external_id)
        chat_approval.stage(db,person,person.external_id,'receipt-'+native,token,offer[1])
        chat_approval.displayed(db,person,person.external_id,'receipt-'+native,native)
    return offer


@pytest.mark.parametrize('event',['remove','boot'])
@pytest.mark.parametrize('mixed',[False,True])
def test_proposal_wait_closes_but_core_pending_proposal_is_unchanged(chat_site, proposal, event, mixed):
    from services import optional_migrations
    from services.revisions import RevisionStore
    store,_,person,room=chat_site
    heartbeat(chat_site,'0'*32)
    if mixed:
        turn,action=waiting(chat_site)
    else:
        turn=agent_turns.admit_turn(person,room,'synthetic-proposal-request').turn
    offer=proposal_card(chat_site,turn,proposal)
    journal=RevisionStore()
    with journal._connect() as db:
        before=tuple(db.execute('SELECT * FROM proposals WHERE id=?',(proposal['id'],)).fetchone())
    if event=='boot':
        heartbeat(chat_site,'1'*32,101)
    else:
        with store.transaction() as db:
            op=optional_migrations.begin(db,kind='remove_keep',direction='forward',source='harness',destination='removed:kept',
                install_id='synthetic',authoritative='harness',manifest_sha256=None,intent={})
            optional_migrations.set_draining(db,op['id'])
            bot_removal.prepare(db,erase=False,operation_id=op['id'])
    with journal._connect() as db:
        assert tuple(db.execute('SELECT * FROM proposals WHERE id=?',(proposal['id'],)).fetchone())==before
        assert db.execute('SELECT state FROM proposals WHERE id=?',(proposal['id'],)).fetchone()[0]=='pending'
    with store.transaction() as db:
        assert db.execute('SELECT state FROM agent_turns WHERE turn_id=?',(turn.turn_id,)).fetchone()[0]=='failed'
        assert db.execute('SELECT used FROM chat_decision_cards WHERE item=?',(proposal['id'],)).fetchone()[0]==1
        assert db.execute('SELECT count(*) FROM agent_resumes WHERE ref_id=?',(proposal['id'],)).fetchone()[0]==0
        if mixed:
            assert db.execute('SELECT 1 FROM chat_action_intents WHERE id=?',(action['id'],)).fetchone() is None


def test_same_pending_proposal_gets_fresh_card_owned_by_later_turn(chat_site, proposal):
    from services import chat_approval
    store,_,person,room=chat_site
    heartbeat(chat_site,'0'*32)
    old=agent_turns.admit_turn(person,room,'synthetic-proposal-old').turn
    oldoffer=proposal_card(chat_site,old,proposal)
    heartbeat(chat_site,'1'*32,101)
    new=agent_turns.admit_turn(person,room,'synthetic-proposal-new').turn
    fresh=proposal_card(chat_site,new,proposal,'synthetic-proposal-fresh')
    with store.transaction() as db:
        assert db.execute('SELECT turn_id FROM agent_action_refs WHERE ref_id=?',(proposal['id'],)).fetchone()[0]==new.turn_id
        assert chat_approval.take(db,store,person,person.external_id,action='apply',native='synthetic-proposal-native',proof=oldoffer[1]) is None
        assert chat_approval.take(db,store,person,person.external_id,action='apply',native='synthetic-proposal-fresh',proof=fresh[1]) is not None


def test_old_proposal_handler_keeps_immutable_mint_boot_after_fresh_review(chat_site, proposal):
    import json
    from services import chat_approval
    from api.agent_gateway import _record_card
    store,_,person,room=chat_site
    heartbeat(chat_site,'0'*32)
    old=agent_turns.admit_turn(person,room,'synthetic-paused-proposal').turn
    oldoffer=chat_approval._offer(person,proposal,True,person.external_id)
    heartbeat(chat_site,'1'*32,101)
    fresh=chat_approval._offer(person,proposal,True,person.external_id)
    assert set(oldoffer[1])=={'action','id','version','hash'}
    assert json.loads(json.dumps(oldoffer[1]))==dict(oldoffer[1])
    assert oldoffer[1].origin['boot_id']=='0'*32 and fresh[1].origin['boot_id']=='1'*32
    assert _record_card(old,oldoffer[1],'proposal.apply',{'id':proposal['id']}) is None
    with store.transaction() as db:
        assert db.execute('SELECT state FROM agent_turns WHERE turn_id=?',(old.turn_id,)).fetchone()[0]=='failed'


def test_schema47_legacy_cohort_closes_once_on_verified_changed_boot(chat_site):
    from services.accounts import AccountStore
    store=chat_site[0]
    heartbeat(chat_site,'0'*32)
    turn,proof=waiting(chat_site)
    with store.transaction() as db:
        for table in ('chat_card_origins','agent_card_origins','bot_removal_turns','bot_removal_fences','chat_boot_orders','chat_retired_boots','chat_card_receipt_origins'):
            db.execute('DROP TABLE '+table)
        db.execute('PRAGMA user_version=47')
        db.execute('DELETE FROM schema_migrations WHERE version=48')
    AccountStore()
    heartbeat(chat_site,'1'*32,101)
    with store.transaction() as db:
        assert db.execute('SELECT 1 FROM chat_action_intents WHERE id=?',(proof['id'],)).fetchone() is None
        assert db.execute('SELECT state FROM agent_turns WHERE turn_id=?',(turn.turn_id,)).fetchone()[0]=='failed'
        assert db.execute('SELECT count(*) FROM chat_card_origins').fetchone()[0]==0


def upgrade47(store):
    from services.accounts import AccountStore
    with store.transaction() as db:
        for table in ('chat_card_origins','agent_card_origins','bot_removal_turns','bot_removal_fences','chat_boot_orders','chat_retired_boots','chat_card_receipt_origins'):
            db.execute('DROP TABLE '+table)
        db.execute('DROP TABLE IF EXISTS agent_legacy_cards')
        db.execute('DROP TABLE IF EXISTS agent_legacy_native_cards')
        db.execute('PRAGMA user_version=47')
        db.execute('DELETE FROM schema_migrations WHERE version=48')
    AccountStore()


def test_legacy_cohort_no_changed_boot_preserves_ttl_and_new48_card_is_not_relabelled(chat_site):
    store,_,person,room=chat_site
    heartbeat(chat_site,'0'*32)
    old,proof=waiting(chat_site)
    upgrade47(store)
    heartbeat(chat_site,'0'*32,101)
    with store.transaction() as db:
        assert db.execute('SELECT state FROM chat_action_intents WHERE id=?',(proof['id'],)).fetchone()[0]=='draft'
    heartbeat(chat_site,'1'*32,102)
    fresh,card=waiting(chat_site,request_id='synthetic-schema48-card')
    heartbeat(chat_site,'1'*32,103)
    with store.transaction() as db:
        assert db.execute('SELECT state FROM chat_action_intents WHERE id=?',(card['id'],)).fetchone()[0]=='draft'
        assert db.execute('SELECT count(*) FROM agent_legacy_cards WHERE consumed=0').fetchone()[0]==0
        assert db.execute('SELECT outcome FROM agent_resumes WHERE ref_id=?',(proof['id'],)).fetchone()[0]=='expired'
    # A subsequent real boot change uses normal immutable48 origins, never the consumed cohort.
    heartbeat(chat_site,'2'*32,104)
    with store.transaction() as db:
        assert db.execute('SELECT count(*) FROM agent_resumes WHERE ref_id=?',(proof['id'],)).fetchone()[0]==1
        assert db.execute('SELECT outcome FROM agent_resumes WHERE ref_id=?',(card['id'],)).fetchone()[0]=='expired'


def test_legacy_pending_proposal_chat_closes_while_admin_proposal_stays_pending(chat_site,proposal):
    from services.revisions import RevisionStore
    store,_,person,room=chat_site
    heartbeat(chat_site,'0'*32)
    turn=agent_turns.admit_turn(person,room,'synthetic-legacy-proposal').turn
    proposal_card(chat_site,turn,proposal)
    journal=RevisionStore()
    with journal._connect() as db:
        before=tuple(db.execute('SELECT * FROM proposals WHERE id=?',(proposal['id'],)).fetchone())
    upgrade47(store)
    heartbeat(chat_site,'1'*32,101)
    with store.transaction() as db:
        assert db.execute('SELECT state FROM agent_turns WHERE turn_id=?',(turn.turn_id,)).fetchone()[0]=='failed'
        assert db.execute('SELECT used FROM chat_decision_cards WHERE item=?',(proposal['id'],)).fetchone()[0]==1
        assert db.execute('SELECT count(*) FROM agent_resumes WHERE ref_id=?',(proposal['id'],)).fetchone()[0]==0
    with journal._connect() as db:
        assert tuple(db.execute('SELECT * FROM proposals WHERE id=?',(proposal['id'],)).fetchone())==before


def test_old_handler_does_not_override_same_turn_newboot_proposal_origin(chat_site,proposal):
    from services import chat_approval
    from api.agent_gateway import _record_card
    store,_,person,room=chat_site
    heartbeat(chat_site,'0'*32)
    turn=agent_turns.admit_turn(person,room,'synthetic-overlapping-proposal').turn
    old=chat_approval._offer(person,proposal,True,person.external_id)
    heartbeat(chat_site,'1'*32,101)
    fresh=chat_approval._offer(person,proposal,True,person.external_id)
    assert _record_card(turn,fresh[1],'proposal.apply',{'id':proposal['id']})==proposal['id']
    assert _record_card(turn,old[1],'proposal.apply',{'id':proposal['id']}) is None
    with store.transaction() as db:
        assert db.execute('SELECT state FROM agent_turns WHERE turn_id=?',(turn.turn_id,)).fetchone()[0]=='awaiting'
        assert db.execute('SELECT boot_id FROM agent_card_origins WHERE turn_id=?',(turn.turn_id,)).fetchone()[0]=='1'*32


@pytest.mark.asyncio
async def test_request_card_wrapper_retains_internal_mint_snapshot_without_wire_change(chat_site,proposal,monkeypatch):
    import json
    from types import SimpleNamespace
    from assistant.tools.actions import request_card
    from services import chat_actions, chat_approval, agent_admission
    _,_,person,room=chat_site
    heartbeat(chat_site,'0'*32)
    offer=chat_approval._offer(person,proposal,True,person.external_id)
    monkeypatch.setattr(agent_admission,'admit',lambda *a:SimpleNamespace(allowed=True))
    monkeypatch.setattr(chat_actions,'request',lambda *a,**kw:offer)
    wrapped,_=await request_card(person,person.external_id,'proposal.apply',{'id':proposal['id']},declared_intent='action:proposal.apply')
    assert wrapped[1] is offer[1] and wrapped[1].origin['boot_id']=='0'*32
    assert set(json.loads(json.dumps(wrapped[1])))=={'action','id','version','hash'}


def test_old_proposal_handler_cannot_lock_chat_when_other_turn_owns_fresh_ref(chat_site,proposal):
    from services import chat_approval
    from api.agent_gateway import _record_card
    from dataclasses import replace
    store,_,person,room=chat_site
    heartbeat(chat_site,'0'*32)
    old=agent_turns.admit_turn(person,room,'synthetic-old-cross-chat').turn
    oldoffer=chat_approval._offer(person,proposal,True,person.external_id)
    heartbeat(chat_site,'1'*32,101)
    # Model a second authorized conversation's already-admitted turn. It owns the
    # proposal first while the old Core handler is still paused before recording.
    freshid='f'*32
    freshinv='e'*32
    with store.transaction() as db:
        invcols=[r[1] for r in db.execute('PRAGMA table_info(agent_investigations)')]
        inv=dict(db.execute('SELECT * FROM agent_investigations WHERE id=?',(old.investigation,)).fetchone())
        inv.update(id=freshinv,conversation='different-synthetic-conversation')
        db.execute('INSERT INTO agent_investigations ('+','.join(invcols)+') VALUES ('+','.join('?' for _ in invcols)+')',tuple(inv[c] for c in invcols))
        cols=[r[1] for r in db.execute('PRAGMA table_info(agent_turns)')]
        values=dict(db.execute('SELECT * FROM agent_turns WHERE turn_id=?',(old.turn_id,)).fetchone())
        values.update(turn_id=freshid,investigation=freshinv,request_id='synthetic-new-cross-chat',conversation='different-synthetic-conversation')
        db.execute('INSERT INTO agent_turns ('+','.join(cols)+') VALUES ('+','.join('?' for _ in cols)+')',tuple(values[c] for c in cols))
    fresh=replace(old,turn_id=freshid,investigation=freshinv)
    offer=chat_approval._offer(person,proposal,True,person.external_id)
    assert _record_card(fresh,offer[1],'proposal.apply',{'id':proposal['id']})==proposal['id']
    assert _record_card(old,oldoffer[1],'proposal.apply',{'id':proposal['id']}) is None
    with store.transaction() as db:
        assert db.execute('SELECT state FROM agent_turns WHERE turn_id=?',(old.turn_id,)).fetchone()[0]=='failed'
        assert db.execute('SELECT turn_id FROM agent_action_refs WHERE ref_id=?',(proposal['id'],)).fetchone()[0]==freshid


def test_closed_proposal_card_is_rejected_even_by_replay_capable_write_path(chat_site,proposal):
    from services import chat_approval
    store,_,person,room=chat_site
    heartbeat(chat_site,'0'*32)
    turn=agent_turns.admit_turn(person,room,'synthetic-proposal-write-proof').turn
    offer=proposal_card(chat_site,turn,proposal)
    heartbeat(chat_site,'1'*32,101)
    with store.transaction() as db:
        assert chat_approval.take(db,store,person,person.external_id,action='apply',native='synthetic-proposal-native',proof=offer[1],for_write=True) is None


@pytest.mark.parametrize('outcome',['approved','claimed'])
def test_proposal_execution_truth_preserves_its_recovery_chat(chat_site,proposal,outcome):
    from services.revisions import RevisionStore
    store,_,person,room=chat_site
    heartbeat(chat_site,'0'*32)
    turn=agent_turns.admit_turn(person,room,'synthetic-proposal-effect').turn
    proposal_card(chat_site,turn,proposal)
    journal=RevisionStore()
    with journal._connect() as db:
        if outcome=='approved':
            db.execute("UPDATE proposals SET state='approved' WHERE id=?",(proposal['id'],))
        else:
            db.execute("INSERT INTO proposal_decisions VALUES(?,'synthetic','2026-01-01T00:00:00Z')",(proposal['id'],))
    heartbeat(chat_site,'1'*32,101)
    with store.transaction() as db:
        assert db.execute('SELECT state FROM agent_turns WHERE turn_id=?',(turn.turn_id,)).fetchone()[0]=='awaiting'


def test_retired_boot_report_cannot_revert_current_boot_and_expire_new_card(chat_site):
    store=chat_site[0]
    heartbeat(chat_site,'0'*32)
    heartbeat(chat_site,'1'*32,101)
    turn,proof=waiting(chat_site)
    with pytest.raises(ValueError):
        heartbeat(chat_site,'0'*32,102)
    with store.transaction() as db:
        assert db.execute('SELECT boot_id FROM chat_call_boots').fetchone()[0]=='1'*32
        assert db.execute('SELECT state FROM chat_action_intents WHERE id=?',(proof['id'],)).fetchone()[0]=='draft'


def test_signed_health_order_rejects_delayed_unknown_boot_and_payload_override(chat_site,tmp_path):
    import hashlib,json,secrets,time
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from fastapi import Depends,FastAPI
    from fastapi.testclient import TestClient
    from api import chat_gateway
    from services.chat_boundary import ChatBoundary,ChatVerifier
    from services.route_policy import enforce
    store,_,person,_=chat_site
    key=Ed25519PrivateKey.generate()
    public=tmp_path/'health-order.pub'
    public.write_bytes(key.public_key().public_bytes_raw())
    public.chmod(0o644)
    now=time.time()
    app=FastAPI(dependencies=[Depends(enforce)])
    app.include_router(chat_gateway.router)
    app.add_middleware(ChatBoundary,verifier=ChatVerifier(public,clock=lambda:now),peer_ip='172.31.248.2')
    now+=1
    async def ingress(scope,receive,send):
        await app({**scope,'ava.socket_peer':('172.31.248.2',4555)},receive,send)
    client=TestClient(ingress)
    with store.transaction() as db:
        install=db.execute('SELECT install_id FROM bot_install').fetchone()[0]
    base=time.time_ns()+1_000_000_000
    def post(boot,stamp,**extra):
        body={'op':'health','channel':person.channel,'api_version':2,'install_id':install,'generation':person.generation,
            'boot_id':boot,'state':'ready','last_error':None,'count':0,'license_state':'trial','days_remaining':30,'warn':False,**extra}
        raw=json.dumps(body).encode()
        seconds,fraction=divmod(stamp,1_000_000_000)
        timestamp=f'{seconds}.{fraction:09d}'
        nonce=secrets.token_hex(16)
        digest=hashlib.sha256(raw).hexdigest()
        headers={'Content-Type':'application/json','X-AVA-Nonce':nonce,'X-AVA-Timestamp':timestamp,
            'X-AVA-Content-SHA256':digest,'X-AVA-Signature':key.sign(f'POST\n/internal/chat/control\n{digest}\n{timestamp}\n{nonce}'.encode()).hex()}
        return client.post('/internal/chat/control',content=raw,headers=headers)
    assert post('a'*32,base).status_code==200
    assert post('c'*32,base+2).status_code==200  # Difference of two nanoseconds must survive parsing.
    turn,card=waiting(chat_site)
    assert post('b'*32,base+1).status_code==422  # Never accepted B arrives after C.
    assert post('a'*32,base+3).status_code==422  # Retired A with a fresh timestamp cannot reclaim authority.
    assert post('d'*32,base+2).status_code==422  # Equal timestamp, different boot is ambiguous.
    assert post('e'*32,base-100).status_code==422  # Clock regression stays unready/fails closed.
    assert post('c'*32,base+2,state='stopped').status_code==200  # Same order+boot is a no-op.
    assert post('b'*32,base+1,verified_order_ns=base+100).status_code==422  # Unsigned-in-schema body field cannot override header.
    with store.transaction() as db:
        row=db.execute('SELECT boot_id,ready FROM chat_call_boots').fetchone()
        assert row[:]==('c'*32,1)
        assert db.execute('SELECT timestamp_ns FROM chat_boot_orders').fetchone()[0]==base+2
        assert db.execute('SELECT state FROM chat_action_intents WHERE id=?',(card['id'],)).fetchone()[0]=='draft'


def stage_native(site,proof,native):
    from services import chat_approval
    store,_,person,_=site
    with store.transaction() as db:
        token=chat_approval._advance(db,chat_approval._scope(person,person.external_id),person.link_id,person.external_id)
        chat_approval.stage(db,person,person.external_id,'receipt-'+native,token,proof)
        chat_approval.displayed(db,person,person.external_id,'receipt-'+native,native)


@pytest.mark.parametrize('kind',['action','proposal'])
def test_standalone_schema47_native_card_is_captured_without_agent_turn(chat_site,proposal,kind):
    from services import chat_action_dispatch as dispatch,chat_approval
    from services.chat_service_restart import BoundRestart
    from services.revisions import RevisionStore
    store,_,person,_=chat_site
    heartbeat(chat_site,'0'*32)
    if kind=='action':
        proof=dispatch._issue_bound(person,person.external_id,'service.restart',
            BoundRestart(service='ai_engine',container_id='synthetic',started='2026-01-01T00:00:00Z'))
    else:
        proof=chat_approval._offer(person,proposal,True,person.external_id)[1]
    stage_native(chat_site,proof,'synthetic-standalone')
    upgrade47(store)
    heartbeat(chat_site,'1'*32,101)
    with store.transaction() as db:
        assert db.execute('SELECT used,expires FROM chat_decision_cards WHERE item=?',(proof['id'],)).fetchone()[:]==(1,0)
        if kind=='action':
            assert db.execute('SELECT 1 FROM chat_action_intents WHERE id=?',(proof['id'],)).fetchone() is None
        assert db.execute('SELECT count(*) FROM agent_turns').fetchone()[0]==0
    if kind=='proposal':
        with RevisionStore(read_only=True)._connect() as db:
            assert db.execute('SELECT state FROM proposals WHERE id=?',(proposal['id'],)).fetchone()[0]=='pending'


def test_legacy_native_cohort_is_binding_scoped_and_consumed_before_new48_review(chat_site,business_site,proposal):
    from services import chat_approval,chat_action_dispatch as dispatch
    from services.chat_service_restart import BoundRestart
    store,_,person,_=chat_site
    _,_,business,_=business_site
    heartbeat(chat_site,'0'*32)
    heartbeat(business_site,'0'*32)
    old=chat_approval._offer(person,proposal,True,person.external_id)[1]
    stage_native(chat_site,old,'synthetic-legacy-tg')
    businessproof=dispatch._issue_bound(business,business.external_id,'service.restart',
        BoundRestart(service='ai_engine',container_id='synthetic',started='2026-01-01T00:00:00Z'))
    stage_native(business_site,businessproof,'synthetic-legacy-business')
    upgrade47(store)
    heartbeat(chat_site,'1'*32,101)
    fresh=chat_approval._offer(person,proposal,True,person.external_id)[1]
    stage_native(chat_site,fresh,'synthetic-fresh48-tg')
    heartbeat(chat_site,'1'*32,102)
    with store.transaction() as db:
        assert db.execute("SELECT count(*) FROM chat_decision_cards WHERE native='synthetic-legacy-tg' AND used=0 AND expires>0").fetchone()[0]==0
        assert db.execute("SELECT used FROM chat_decision_cards WHERE native='synthetic-fresh48-tg'").fetchone()[0]==0
        assert db.execute('SELECT state FROM chat_action_intents WHERE id=?',(businessproof['id'],)).fetchone()[0]=='draft'
        assert db.execute('SELECT count(*) FROM agent_legacy_native_cards WHERE channel=? AND consumed=0',(person.channel,)).fetchone()[0]==0
        assert db.execute('SELECT count(*) FROM agent_legacy_native_cards WHERE channel=? AND consumed=0',(business.channel,)).fetchone()[0]==1
    heartbeat(business_site,'1'*32,103)
    with store.transaction() as db:
        assert db.execute('SELECT 1 FROM chat_action_intents WHERE id=?',(businessproof['id'],)).fetchone() is None
        assert db.execute("SELECT used FROM chat_decision_cards WHERE native='synthetic-fresh48-tg'").fetchone()[0]==0


@pytest.mark.parametrize('kind',['action','proposal'])
def test_stamped_standalone48_native_card_closes_only_on_actual_new_boot(chat_site,proposal,kind):
    from services import chat_approval,chat_action_dispatch as dispatch
    from services.chat_service_restart import BoundRestart
    store,_,person,_=chat_site
    heartbeat(chat_site,'0'*32)
    proof=chat_approval._offer(person,proposal,True,person.external_id)[1] if kind=='proposal' else dispatch._issue_bound(
        person,person.external_id,'service.restart',BoundRestart(service='ai_engine',container_id='synthetic',started='2026-01-01T00:00:00Z'))
    stage_native(chat_site,proof,'synthetic-standalone48')
    heartbeat(chat_site,'0'*32,101)
    with store.transaction() as db:
        assert db.execute('SELECT used FROM chat_decision_cards WHERE item=?',(proof['id'],)).fetchone()[0]==0
    heartbeat(chat_site,'1'*32,102)
    with store.transaction() as db:
        assert db.execute('SELECT used,expires FROM chat_decision_cards WHERE item=?',(proof['id'],)).fetchone()[:]==(1,0)


def test_unproved_legacy_native_binding_is_left_untouched(chat_site):
    from services import chat_action_dispatch as dispatch
    from services.chat_service_restart import BoundRestart
    store,_,person,_=chat_site
    heartbeat(chat_site,'0'*32)
    proof=dispatch._issue_bound(person,person.external_id,'service.restart',
        BoundRestart(service='ai_engine',container_id='synthetic',started='2026-01-01T00:00:00Z'))
    stage_native(chat_site,proof,'synthetic-unproved-native')
    with store.transaction() as db:
        db.execute("UPDATE chat_decision_cards SET scope='unproved-scope' WHERE item=?",(proof['id'],))
    upgrade47(store)
    heartbeat(chat_site,'1'*32,101)
    with store.transaction() as db:
        assert db.execute('SELECT count(*) FROM agent_legacy_native_cards').fetchone()[0]==0
        assert db.execute('SELECT used FROM chat_decision_cards WHERE item=?',(proof['id'],)).fetchone()[0]==0
        assert db.execute('SELECT state FROM chat_action_intents WHERE id=?',(proof['id'],)).fetchone()[0]=='draft'


@pytest.mark.parametrize('state',['reserved','dispatching','observing','deferred','done'])
def test_legacy_native_cohort_preserves_non_draft_effects(chat_site,state):
    from services import chat_action_dispatch as dispatch
    from services.chat_service_restart import BoundRestart
    store,_,person,_=chat_site
    heartbeat(chat_site,'0'*32)
    proof=dispatch._issue_bound(person,person.external_id,'service.restart',
        BoundRestart(service='ai_engine',container_id='synthetic',started='2026-01-01T00:00:00Z'))
    stage_native(chat_site,proof,'synthetic-legacy-effect')
    with store.transaction() as db:
        db.execute('UPDATE chat_action_intents SET state=? WHERE id=?',(state,proof['id']))
        before=tuple(db.execute('SELECT * FROM chat_action_intents WHERE id=?',(proof['id'],)).fetchone())
    upgrade47(store)
    heartbeat(chat_site,'1'*32,101)
    with store.transaction() as db:
        assert tuple(db.execute('SELECT * FROM chat_action_intents WHERE id=?',(proof['id'],)).fetchone())==before
        assert db.execute('SELECT used FROM chat_decision_cards WHERE item=?',(proof['id'],)).fetchone()[0]==0
        assert db.execute('SELECT consumed FROM agent_legacy_native_cards WHERE item=?',(proof['id'],)).fetchone()[0]==1


def test_delayed_old_proposal_handler_preserves_fresh_ordinary_native_card(chat_site,proposal):
    from services import chat_approval
    from api.agent_gateway import _record_card
    store,_,person,room=chat_site
    heartbeat(chat_site,'0'*32)
    old=agent_turns.admit_turn(person,room,'synthetic-paused-ordinary-collateral').turn
    oldoffer=chat_approval._offer(person,proposal,True,person.external_id)
    heartbeat(chat_site,'1'*32,101)
    # Harness unavailable: the ordinary path offers a fresh card without an agent ref.
    fresh=chat_approval._offer(person,proposal,True,person.external_id)
    stage_native(chat_site,fresh[1],'synthetic-fresh-ordinary')
    assert _record_card(old,oldoffer[1],'proposal.apply',{'id':proposal['id']}) is None
    with store.transaction() as db:
        assert db.execute('SELECT state FROM agent_turns WHERE turn_id=?',(old.turn_id,)).fetchone()[0]=='failed'
        assert db.execute("SELECT used FROM chat_decision_cards WHERE native='synthetic-fresh-ordinary'").fetchone()[0]==0
        assert chat_approval.take(db,store,person,person.external_id,action='apply',native='synthetic-fresh-ordinary',proof=fresh[1],for_write=True) is not None


@pytest.mark.parametrize('undo_state',['pending','claimed','completed'])
def test_existing_undo_result_producer_stamps_current_boot_and_preserves_result_truth(chat_site,proposal,signed,monkeypatch,undo_state):
    from services import chat_approval
    from services.revisions import RevisionStore
    from chat.test_apply import wire
    store,_,person,_=chat_site
    heartbeat(chat_site,'0'*32)
    token=chat_approval.begin_turn(person,person.external_id)
    journal=RevisionStore()
    with journal._connect() as db:
        db.execute("UPDATE proposals SET state='approved',applied_revs='[1]' WHERE id=?",(proposal['id'],))
        before=tuple(db.execute('SELECT * FROM proposals WHERE id=?',(proposal['id'],)).fetchone())
    monkeypatch.setattr(chat_approval,'decide',lambda *a,**kw:{'id':proposal['id'],'hash':proposal['content_hash'],
        'revision':1,'steps':[],'first_use':False,'turn':token})
    response=signed('/internal/chat/proposal-decision',{**wire(person),'action':'apply','native':'synthetic-applied-card'})
    assert response.status_code==200
    result=response.json()
    assert result['card']['kind']=='change_applied'
    with store.transaction() as db:
        chat_approval.displayed(db,person,person.external_id,result['receipt'],'synthetic-undo-result')
        assert db.execute('SELECT boot_id FROM chat_card_receipt_origins WHERE receipt=?',(chat_approval._receipt(result['receipt']),)).fetchone()[0]=='0'*32
        if undo_state=='completed':
            db.execute("INSERT INTO chat_approval_results VALUES(?,'undo',1,?,2,?,?,0)",(proposal['id'],proposal['content_hash'],person.on_behalf_of.id,person.channel))
    if undo_state=='claimed':
        chat_approval._outbox(journal)
        with journal._connect() as db:
            db.execute("INSERT INTO chat_decision_outbox(item,action,version,account,channel,actor_name,digest) VALUES(?,'undo',1,?,?,'synthetic',?)",
                (proposal['id'],person.on_behalf_of.id,person.channel,proposal['content_hash']))
    heartbeat(chat_site,'1'*32,101)
    with store.transaction() as db:
        card=db.execute("SELECT used,expires FROM chat_decision_cards WHERE native='synthetic-undo-result'").fetchone()
        assert (card[0]==1 and card[1]==0) if undo_state=='pending' else (card[0]==0 and card[1]>0)
    with journal._connect() as db:
        assert tuple(db.execute('SELECT * FROM proposals WHERE id=?',(proposal['id'],)).fetchone())==before


@pytest.mark.parametrize('full_at',['stamp_in','stage_origin_in'])
def test_applied_result_survives_undo_metadata_saturation(chat_site,proposal,signed,monkeypatch,full_at):
    from services import chat_approval, agent_card_recovery
    from chat.test_apply import wire
    _,_,person,_=chat_site
    token=chat_approval.begin_turn(person,person.external_id)
    monkeypatch.setattr(chat_approval,'decide',lambda *a,**kw:{'id':proposal['id'],'hash':proposal['content_hash'],
        'revision':7,'steps':[],'first_use':False,'turn':token})
    def full(*a, **kw):
        raise agent_card_recovery.MetadataFull('Live approval metadata is full')
    monkeypatch.setattr(agent_card_recovery,full_at,full)
    result=signed('/internal/chat/proposal-decision',{**wire(person),'action':'apply','native':'synthetic-applied-card'})
    assert result.status_code==200
    assert result.json()['kind']=='text'
    assert 'Applied in revision 7' in result.json()['text']
    assert 'Change History' in result.json()['text']


def test_proposal_metadata_saturation_returns_guidance_without_mutating_proposal(chat_site,proposal,monkeypatch):
    from services import chat_approval, agent_card_recovery
    from services.revisions import RevisionStore
    _,_,person,_=chat_site
    with RevisionStore(read_only=True)._connect() as db:
        before=tuple(db.execute('SELECT * FROM proposals WHERE id=?',(proposal['id'],)).fetchone())
    def full(*a, **kw):
        raise agent_card_recovery.MetadataFull('Live approval metadata is full')
    monkeypatch.setattr(agent_card_recovery,'stamp_in',full)
    response,proof=chat_approval._offer(person,proposal,True,person.external_id)
    assert proof is None and response['kind']=='text'
    assert 'Admin Change History' in response['text']
    with RevisionStore(read_only=True)._connect() as db:
        assert tuple(db.execute('SELECT * FROM proposals WHERE id=?',(proposal['id'],)).fetchone())==before
