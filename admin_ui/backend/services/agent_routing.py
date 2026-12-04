"""Gateway routing to the assistant container and delivery of its replies (AG1 §2.4, §8).

The agent answers a chat message only when it is enabled, bootstrapped, seen within the
last 30 seconds, on agent API version 1, and the engine's assistant allowlist is version
3 or later. Otherwise Core answers with its own runtime.

Once the agent accepts a turn (202) there is no fallback for that message. The bot's
message request waits for the reply for at most ``SYNC_WINDOW`` seconds (the bot gives up
on a request after 60 s), so a quick reply or approval card returns through the normal
receipt path. After that the bot receives a fixed "still working" notice, unless a
progress line is already showing, and later replies are delivered through the signed
delivery poll. At 220 s Core finalises the turn as failed with a fixed message and sends
``/cancel``.

While a turn runs, the poll's listing names its chat in ``working`` (the bot shows typing
there), and the kernel's latest progress line is kept as one reply row (``reply_seq`` 0)
that the bot shows after 5 s and edits in place; the turn's next reply replaces it.
WhatsApp gets no progress lines.
"""
import asyncio
from contextlib import asynccontextmanager, closing
from dataclasses import dataclass
import json
import hashlib
import logging
import secrets
import time

from services import agent_store, agent_turns

AGENT_API_VERSION = 1
ENGINE_TOOLS_VERSION = 3
HEALTH_SECONDS = 30
SYNC_WINDOW = 45
TURN_SECONDS = 220
STILL_WORKING = "I'm still working on this; the answer will land here."
TIMED_OUT = "I couldn't finish this in time, and nothing changed. Send it again to retry."
QUEUED = "I'm finishing your previous request first. I'll answer this one next."
QUEUE_FULL = "I'm still working on earlier requests. Send this again in a few minutes."
HANDOFF_FAILED = "I couldn't start your new request. Send it again."
DROPPED = "I couldn't get to a queued request in time. Send it again."
CARD_LATE = "I prepared a confirmation card for this. Send me any message and I'll show it here."
PROGRESS_SEQ = 0
PROGRESS_AFTER = 5
PROGRESS_CHARS = 80
WORKING = ("admitted", "running")
_now = time.time
_waiters = {}
_engine = {"version": None, "at": 0.0}


@dataclass(frozen=True)
class Item:
    kind: str  # text | card | none (a progress line already shows; the reply follows by the poll)
    text: str = ""
    offer: tuple | None = None
    privacy_notice: bool = False


def agent_config():
    """operator_assistant.agent from the merged configuration, validated by the engine's model."""
    from api.config import _read_merged_config_dict
    from src.config import AppConfig
    model = AppConfig.model_fields["operator_assistant"].annotation
    try:
        section = (_read_merged_config_dict().get("operator_assistant") or {})
        return model.model_validate(section).agent.model_dump()
    except (OSError, TypeError, ValueError, AttributeError):
        return model().agent.model_dump()


def engine_version():
    return _engine["version"] if _now() - _engine["at"] < 60 else None


async def refresh_engine_version():
    """Read assistant_tools_version from the engine's /health (version 1 when absent)."""
    import httpx
    from api.system import _ai_engine_health_urls, _get_health_api_token
    urls = await asyncio.to_thread(_ai_engine_health_urls, "/health")
    token = await asyncio.to_thread(_get_health_api_token)
    async with httpx.AsyncClient(timeout=httpx.Timeout(2, connect=1), trust_env=False, follow_redirects=False) as client:
        for url in urls:
            try:
                response = await client.get(url, headers={"Authorization": f"Bearer {token}"} if token else {})
            except httpx.HTTPError:
                continue
            if response.status_code == 200:
                try:
                    version = response.json().get("assistant_tools_version", 1)
                except ValueError:
                    continue
                _engine.update(version=version if type(version) is int else 1, at=_now())
                return _engine["version"]
    return None


def available(principal=None):
    """The version triple and recency gate; never raises."""
    from services import agent_client
    try:
        from services.assistant_models import agent_enabled
        # The Tools switch (operator_assistant.agent.enabled) is the operator's control.
        if not agent_client.configured() or not agent_enabled():
            return False
        version = engine_version()
        if version is None or version < ENGINE_TOOLS_VERSION:
            return False
        rows = agent_store.read("SELECT health,last_seen_at,api_version FROM agent_install WHERE id=1")
        if not rows:
            return False
        row = rows[0]
        return (row["health"] == "bootstrapped" and row["api_version"] == AGENT_API_VERSION
                and row["last_seen_at"] is not None and _now() - row["last_seen_at"] <= HEALTH_SECONDS)
    except Exception:
        return False


# Replies -----------------------------------------------------------------------------

def _enqueue(turn_id, kind, text, *, reply_seq=None, evidence=()):
    """Persist one outbox reply for the delivery poll; idempotent on (turn_id, reply_seq)."""
    with agent_store.store().transaction() as db:
        if reply_seq is None:
            reply_seq = 1_000_000 + db.execute("SELECT count(*) FROM agent_replies WHERE turn_id=? AND reply_seq>=1000000",
                                               (turn_id,)).fetchone()[0]
        db.execute("""INSERT OR IGNORE INTO agent_replies(turn_id,reply_seq,kind,text,evidence_json,created,delivery,handle)
            VALUES(?,?,?,?,?,?,'due',?)""", (turn_id, reply_seq, kind, text[:4000], json.dumps(list(evidence)), _now(),
                                              secrets.token_hex(16)))


def store_reply(turn_id, reply_seq, kind, text, evidence, *, privacy_notice=False):
    """Record an agent reply; returns False for a duplicate (turn_id, reply_seq)."""
    with agent_store.store().transaction() as db:
        if db.execute("SELECT 1 FROM agent_turns WHERE turn_id=? AND state IN ('admitted','running','awaiting')",(turn_id,)).fetchone() is None:
            return False
        cursor = db.execute("""INSERT OR IGNORE INTO agent_replies(turn_id,reply_seq,kind,text,evidence_json,created,privacy_notice)
            VALUES(?,?,?,?,?,?,?)""", (turn_id, reply_seq, kind, text[:4000], json.dumps(list(evidence)), _now(), int(privacy_notice)))
        return cursor.rowcount == 1


def store_progress(turn_id, text):
    """Keep the turn's latest progress line; one that was already shown is shown again as an edit."""
    text = " ".join(text.split())[:PROGRESS_CHARS]
    with agent_store.store().transaction() as db:
        row = db.execute("SELECT delivery FROM agent_replies WHERE turn_id=? AND reply_seq=?",
                         (turn_id, PROGRESS_SEQ)).fetchone()
        if row is None:
            db.execute("""INSERT INTO agent_replies(turn_id,reply_seq,kind,text,created,delivery,handle)
                VALUES(?,?,'notice',?,?,'due',?)""", (turn_id, PROGRESS_SEQ, text, _now(), secrets.token_hex(16)))
        elif row["delivery"] in ("sent", "uncertain"):
            db.execute("""UPDATE agent_replies SET text=?,delivery='due',receipt=NULL,lease=NULL
                WHERE turn_id=? AND reply_seq=?""", (text, turn_id, PROGRESS_SEQ))
        elif row["delivery"] != "withheld":
            db.execute("UPDATE agent_replies SET text=? WHERE turn_id=? AND reply_seq=?", (text, turn_id, PROGRESS_SEQ))


def withhold_progress(turn_id):
    """A progress line not yet on its way is dropped once the turn has an answer."""
    with agent_store.store().transaction() as db:
        db.execute("""UPDATE agent_replies SET delivery='withheld',receipt=NULL WHERE turn_id=? AND reply_seq=?
            AND delivery IN ('due','claimed')""", (turn_id, PROGRESS_SEQ))


def progress_shown(turn_id):
    rows = agent_store.read("SELECT delivery FROM agent_replies WHERE turn_id=? AND reply_seq=?", (turn_id, PROGRESS_SEQ))
    return bool(rows) and rows[0]["delivery"] in ("attempted", "sent", "uncertain")


def remember_question(turn_id, text):
    """Keep a turn's question with the turn until its answer is recorded, so a restart does not lose it."""
    with agent_store.store().transaction() as db:
        db.execute("UPDATE agent_turns SET question=? WHERE turn_id=?", (text[:4000], turn_id))


def _take_question(db, turn_id):
    row = db.execute("SELECT question FROM agent_turns WHERE turn_id=?", (turn_id,)).fetchone()
    db.execute("UPDATE agent_turns SET question=NULL WHERE turn_id=?", (turn_id,))
    return (row["question"] if row else None) or ""


def remember_answer(turn, actor, text):
    """An answer the poll delivers joins the chat's conversation memory, as the message request does for its own."""
    from services import chat_memory
    with agent_store.store().transaction() as db:
        question = _take_question(db, turn.turn_id)
    return chat_memory.append(actor, turn.room, turn.conversation, question, text)


def deliver(turn_id, reply_seq, item):
    """Hand a reply to the waiting message request, or queue it for the delivery poll."""
    with agent_store.store().transaction() as db:
        if db.execute("SELECT 1 FROM agent_cancel_outbox WHERE turn_id=?",(turn_id,)).fetchone():
            if reply_seq is not None:
                db.execute("UPDATE agent_replies SET delivery='withheld',receipt=NULL WHERE turn_id=? AND reply_seq=?",(turn_id,reply_seq))
            return "withheld"
        if item.kind == "card":
            from services import bot_removal
            from services import agent_card_recovery
            proof=item.offer[1] if item.offer else None
            if bot_removal.card_fenced_in(db, turn_id) or (proof and agent_card_recovery.stale_boot_in(db,turn_id,proof['id'])):
                return "withheld"
        waiter = _waiters.get(turn_id)
        if waiter is not None and not waiter.done():
            waiter.set_result(item)
            mode = "sync"
        else:
            mode = "due"
        if mode == "sync":
            _take_question(db, turn_id)  # The message request records this exchange itself.
        elif item.kind == "card" and item.offer is not None:
            # The bot can only show a card in answer to a message: keep it for the next one.
            db.execute("UPDATE agent_turns SET late_card=? WHERE turn_id=?", (json.dumps(list(item.offer)), turn_id))
        if reply_seq is None:
            db.execute("""INSERT INTO agent_replies(turn_id,reply_seq,kind,text,created,delivery,handle)
                VALUES(?,(SELECT coalesce(max(reply_seq),0)+1000000 FROM agent_replies WHERE turn_id=?),'notice',?,?,?,?)""",
                       (turn_id, turn_id, item.text or CARD_LATE, _now(), mode, secrets.token_hex(16)))
        else:
            db.execute("UPDATE agent_replies SET delivery=?,handle=? WHERE turn_id=? AND reply_seq=? AND delivery IS NULL",
                       (mode, secrets.token_hex(16), turn_id, reply_seq))
    return mode


def take_late_card(principal, conversation):
    """The confirmation card this sender's waiting turn prepared after its message request gave up, once."""
    with agent_store.store().transaction() as db:
        row = db.execute("""SELECT turn_id,late_card FROM agent_turns WHERE conversation=? AND sender_link_id=?
            AND state='awaiting' AND late_card IS NOT NULL ORDER BY admitted_at DESC LIMIT 1""",
                         (conversation, principal.link_id)).fetchone()
        if row is None:
            return None
        db.execute("UPDATE agent_turns SET late_card=NULL WHERE turn_id=?", (row["turn_id"],))
    card, proof = json.loads(row["late_card"])
    return card, proof


async def route(principal, conversation, request_id, text, language):
    """Admit and hand off a message. Returns an Item, or None when Core should answer itself.

    Show an earlier late card while handing an admitted owner follow-up to its own turn.
    """
    from services import agent_client
    budget = (await asyncio.to_thread(agent_config))["budget"]
    try:
        admitted = await asyncio.to_thread(agent_turns.admit_turn, principal, conversation, request_id,
                                           {"text": text, "language": language, "link": principal.link_id},
                                           budget=budget, external_admission=True)
    except agent_turns.Stale:
        return None
    late = await asyncio.to_thread(take_late_card, principal, conversation)
    if late is not None:
        if isinstance(admitted,agent_turns.Admitted):
            # The card occupies this HTTP reply. The follow-up still starts now;
            # its eventual answer uses the durable delivery outbox, not FIFO.
            if not await _post_turn(admitted.turn,text,language):
                await asyncio.to_thread(agent_turns.set_state,admitted.turn.turn_id,"failed")
                await asyncio.to_thread(_enqueue,admitted.turn.turn_id,"notice",HANDOFF_FAILED,reply_seq=1_000_000)
        return Item("card", offer=late)
    if isinstance(admitted, agent_turns.Queued):
        return Item("text", QUEUED)
    if isinstance(admitted, agent_turns.Full):
        return Item("text", QUEUE_FULL)
    turn = admitted.turn
    waiter = asyncio.get_running_loop().create_future()
    _waiters[turn.turn_id] = waiter
    try:
        accepted = await _post_turn(turn, text, language)
        if not accepted:
            await asyncio.to_thread(agent_turns.set_state, turn.turn_id, "failed")
            return None
        try:
            return await asyncio.wait_for(asyncio.shield(waiter), timeout=SYNC_WINDOW)
        except asyncio.TimeoutError:
            # The fixed notice is the fallback for chats that saw no progress line.
            if await asyncio.to_thread(progress_shown, turn.turn_id):
                return Item("none")
            return Item("text", STILL_WORKING)
    finally:
        _waiters.pop(turn.turn_id, None)


async def _post_turn(turn, text, language):
    """POST /turn, retrying the same turn id once on a lost response; False if never accepted."""
    from services import agent_client
    payload = {"turn_id": turn.turn_id, "investigation": turn.investigation, "conversation": turn.conversation,
               "conversation_epoch": turn.conversation_epoch, "text": text, "attachments": [], "reply_language": language}
    remember_question(turn.turn_id, text)
    for _ in range(2):
        try:
            status, data = await agent_client.post("/turn", payload)
        except agent_client.AgentUnavailable:
            continue
        if status == 202 and isinstance(data, dict) and data.get("accepted") is True:
            await asyncio.to_thread(agent_turns.set_state, turn.turn_id, "running", from_states=("admitted",))
            return True
        return False
    return False


# Delivery poll (signed bot deliveries) -------------------------------------------------

def _destination(db, turn_id):
    row = db.execute("""SELECT t.sender_link_id,r.group_id,r.channel,r.binding,r.room,l.external_id
        FROM agent_turns t JOIN chat_memory_rooms r ON r.epoch=t.conversation
        JOIN chat_links l ON l.id=t.sender_link_id WHERE t.turn_id=?""", (turn_id,)).fetchone()
    return row


def notice_items(db, cmd):
    now = int(_now())
    db.execute("""UPDATE agent_replies SET delivery=CASE WHEN delivery='attempted' THEN 'uncertain' ELSE 'due' END,
        receipt=NULL,lease=NULL WHERE delivery IN ('attempted','claimed') AND lease<=?""", (now,))
    # A progress line waits 5 s into its live turn and never goes to WhatsApp.
    rows = db.execute("""SELECT a.handle FROM agent_replies a JOIN agent_turns t ON t.turn_id=a.turn_id
        JOIN chat_memory_rooms r ON r.epoch=t.conversation
        WHERE a.delivery='due' AND r.channel=? AND r.binding=? AND (a.reply_seq!=? OR (t.state IN (?,?)
        AND t.admitted_at<=? AND r.channel!='whatsapp')) ORDER BY a.created LIMIT 8""",
                      (cmd.channel, cmd.installation_binding, PROGRESS_SEQ, *WORKING, now - PROGRESS_AFTER)).fetchall()
    return [{"handle": r["handle"], "state": "due"} for r in rows]


def working(db, cmd):
    """Chats on this installation with a turn still being worked on (the bot shows typing)."""
    rows = db.execute("""SELECT t.admitted_at,r.group_id,l.external_id FROM agent_turns t
        JOIN chat_memory_rooms r ON r.epoch=t.conversation JOIN chat_links l ON l.id=t.sender_link_id
        WHERE t.state IN (?,?) AND t.admitted_at>? AND r.channel=? AND r.binding=? ORDER BY t.admitted_at""",
                      (*WORKING, _now() - TURN_SECONDS, cmd.channel, cmd.installation_binding)).fetchall()
    return [{"channel": cmd.channel, "chat_id": r["group_id"] or r["external_id"], "since": int(r["admitted_at"])}
            for r in rows]


def notice_exchange(db, store, cmd):
    """One native attempt per agent reply, scoped to the current installation."""
    from services import chat_subscriptions
    now = int(_now())
    if cmd.op == "claim":
        row = db.execute("SELECT * FROM agent_replies WHERE handle=?", (cmd.handle,)).fetchone()
    else:
        row = db.execute("SELECT * FROM agent_replies WHERE receipt=?", (chat_subscriptions._digest(cmd.receipt),)).fetchone()
    if row is None:
        return None
    progress = row["reply_seq"] == PROGRESS_SEQ
    target = _destination(db, row["turn_id"])
    if target is None or target["channel"] != cmd.channel or target["binding"] != cmd.installation_binding:
        return None
    if cmd.op == "finish":
        if row["delivery"] == cmd.outcome:
            return {"state": cmd.outcome}
        if row["delivery"] != "attempted" and not (row["delivery"] == "claimed" and cmd.outcome == "held"):
            raise chat_subscriptions.Conflict()
        if cmd.outcome == 'sent' and row['privacy_notice']:
            if (row['lease'] or 0) <= now:
                raise chat_subscriptions.Conflict()
            turn = db.execute('SELECT * FROM agent_turns WHERE turn_id=?', (row['turn_id'],)).fetchone()
            room = db.execute('SELECT * FROM chat_memory_rooms WHERE epoch=?', (turn['conversation'],)).fetchone()
            actor = agent_turns._actor_in(db, store, turn, room) if room is not None else None
            from services import chat_approval
            if actor is None or agent_turns.authority_hash(actor) != turn['capabilities_hash'] or not chat_approval.eligible(actor, db):
                return {'state': 'held'}
            db.execute('INSERT OR REPLACE INTO chat_privacy_notices(link_id,account_version,generation) VALUES(?,?,?)', (actor.link_id, actor.account_version, actor.generation))
        db.execute("UPDATE agent_replies SET delivery=?,lease=? WHERE turn_id=? AND reply_seq=?",
                   ("due" if cmd.outcome == "held" else cmd.outcome, now + 60, row["turn_id"], row["reply_seq"]))
        return {"state": cmd.outcome}
    if cmd.op == "claim":
        if row["delivery"] != "due" or (row["lease"] or 0) > now:
            raise chat_subscriptions.Conflict()
    elif row["delivery"] != "claimed" or row["lease"] <= now:
        raise chat_subscriptions.Conflict()
    # The sender must still hold the authority the turn was admitted with.
    turn = db.execute("SELECT * FROM agent_turns WHERE turn_id=?", (row["turn_id"],)).fetchone()
    if progress and turn["state"] not in WORKING:
        db.execute("UPDATE agent_replies SET delivery='withheld',receipt=NULL WHERE turn_id=? AND reply_seq=?",
                   (row["turn_id"], row["reply_seq"]))
        return {"state": "held"}
    room = db.execute("SELECT * FROM chat_memory_rooms WHERE epoch=?", (turn["conversation"],)).fetchone()
    actor = agent_turns._actor_in(db, store, turn, room) if room is not None else None
    if actor is None or agent_turns.authority_hash(actor) != turn["capabilities_hash"]:
        db.execute("UPDATE agent_replies SET delivery='withheld',receipt=NULL WHERE turn_id=? AND reply_seq=?",
                   (row["turn_id"], row["reply_seq"]))
        return {"state": "held"}
    if chat_subscriptions._delivery_mode(db, actor, now) != {"mode": "text"}:
        db.execute("UPDATE agent_replies SET delivery='due',lease=?,receipt=NULL WHERE turn_id=? AND reply_seq=?",
                   (now + 60, row["turn_id"], row["reply_seq"]))
        return {"state": "held"}
    if cmd.op == "claim":
        receipt = secrets.token_urlsafe(32)
        db.execute("UPDATE agent_replies SET delivery='claimed',receipt=?,lease=? WHERE turn_id=? AND reply_seq=?",
                   (chat_subscriptions._digest(receipt), now + 60, row["turn_id"], row["reply_seq"]))
    else:
        receipt = cmd.receipt
        db.execute("UPDATE agent_replies SET delivery='attempted',lease=? WHERE turn_id=? AND reply_seq=?",
                   (now + 60, row["turn_id"], row["reply_seq"]))
    group = target["group_id"] or None
    result = {"receipt": receipt, "destination": group or target["external_id"],
              "destination_kind": "group" if group else "direct", "mode": "text"}
    if cmd.op == "attempt":
        from assistant.redaction import redact_for
        result["text"] = redact_for(actor, row["text"])[:4096]
        # Optional (L3): the bot edits one progress message per chat; any other reply of the turn replaces it.
        result["progress"] = "show" if progress else "replace"
    return result


# Maintenance ---------------------------------------------------------------------------

def _reconcile_proposals(*, timeout=False, turn_id=None):
    """Fair bounded journal/account reconciliation; a timeout rechecks its exact turn."""
    from services.agent_postconditions import proposal_authority
    from services import chat_approval
    query = """SELECT a.*,t.admitted_at FROM agent_action_refs a JOIN agent_turns t ON t.turn_id=a.turn_id
        WHERE a.kind='proposal' AND a.name='proposal.apply' AND t.state='awaiting'"""
    if turn_id is not None:
        rows = agent_store.read(query + ' AND t.turn_id=?', (turn_id,))
    else:
        cursor = agent_store.read('SELECT proposal_cursor FROM agent_settings WHERE id=1')[0][0]
        rows = agent_store.read(query + ' AND a.ref_id>? ORDER BY a.ref_id LIMIT 64', (cursor,))
        if not rows and cursor:
            rows = agent_store.read(query + ' ORDER BY a.ref_id LIMIT 64')
        if rows:
            with agent_store.store().transaction() as db:
                db.execute('UPDATE agent_settings SET proposal_cursor=? WHERE id=1', (rows[-1]['ref_id'],))
    for row in rows:
        inputs = json.loads(row['inputs_json'])
        record = proposal_authority(row['ref_id'], inputs)
        proof = inputs.get('_proposal_proof')
        if not isinstance(proof, dict):
            proof = {'version':record.get('version'), 'digest':record.get('digest')} if '_proposal_proof' not in inputs else {}
        outcome = record.get('outcome')
        if outcome is None and timeout and row['admitted_at'] <= _now() - TURN_SECONDS - chat_approval.TTL:
            outcome = 'unknown' if record.get('uncertain') else 'expired'
        if outcome is None:
            continue
        version = proof.get('version')
        version = version if type(version) is int and version >= 1 else 0
        identity = hashlib.sha256(json.dumps(['proposal', row['ref_id'], version, proof.get('digest')], separators=(',', ':')).encode()).hexdigest()[:32]
        with agent_store.store().transaction() as db:
            # Cancellation/revocation may have won while the independent journal was read.
            current = db.execute('SELECT state FROM agent_turns WHERE turn_id=?', (row['turn_id'],)).fetchone()
            owner = db.execute('SELECT turn_id,inputs_json FROM agent_action_refs WHERE ref_id=?', (row['ref_id'],)).fetchone()
            if current is None or current['state'] != 'awaiting' or owner is None or (owner['turn_id'],owner['inputs_json']) != (row['turn_id'],row['inputs_json']):
                continue
            db.execute("INSERT OR IGNORE INTO agent_resumes(resume_id,turn_id,kind,ref_id,outcome,outcome_seq) VALUES(?,?,'proposal',?,?,?)",
                       (identity,row['turn_id'],row['ref_id'],outcome,version * 2))


def _unknown_outcome(row):
    """Core publishes uncertainty directly, including to N-1 harnesses without an unknown enum."""
    text = 'AVA could not determine whether this operation completed. Check the current state before retrying.'
    now = _now()
    with agent_store.store().transaction() as db:
        pending = db.execute('SELECT delivered_at FROM agent_resumes WHERE resume_id=?', (row['resume_id'],)).fetchone()
        if pending is None or pending[0] is not None:
            return
        db.execute("INSERT OR IGNORE INTO agent_replies(turn_id,reply_seq,kind,text,created,delivery,handle) VALUES(?,?,'notice',?,?,'due',?)", (row['turn_id'],2_000_000+row['outcome_seq'],text,now,secrets.token_hex(16)))
        db.execute('UPDATE agent_resumes SET delivered_at=?,acked_at=? WHERE resume_id=?', (now,now,row['resume_id']))
        db.execute("UPDATE agent_turns SET state='finished',finished_at=?,question=NULL,late_card=NULL WHERE turn_id=?", (now,row['turn_id']))
        db.execute("UPDATE agent_investigations SET state='closed',closed_at=?,close_reason='unknown_outcome' WHERE id=?", (now,row['investigation']))
        db.execute('INSERT OR IGNORE INTO agent_cancel_outbox(turn_id,created) VALUES(?,?)', (row['turn_id'],now))


def _timeout_text(turn_id):
    outcomes = {r[0] for r in agent_store.read('SELECT outcome FROM agent_resumes WHERE turn_id=?', (turn_id,))}
    if 'executed' in outcomes:
        return 'The approved operation ran, but AVA could not finish checking the result. Check the current state before retrying.'
    from services.agent_postconditions import proposal_authority
    for ref in agent_store.read("SELECT ref_id,name,inputs_json FROM agent_action_refs WHERE turn_id=? AND kind='proposal'", (turn_id,)):
        if ref['name'] != 'proposal.apply':
            outcomes.add('unknown')
            continue
        record = proposal_authority(ref['ref_id'], json.loads(ref['inputs_json']))
        if record.get('outcome') == 'executed':
            return 'The approved operation ran, but AVA could not finish checking the result. Check the current state before retrying.'
        if record.get('outcome') == 'unknown' or record.get('uncertain'):
            outcomes.add('unknown')
    uncertain = agent_store.read("""SELECT 1 FROM agent_action_refs a JOIN chat_action_intents i ON i.id=a.ref_id
        WHERE a.turn_id=? AND a.kind='action' AND i.state NOT IN ('draft','refused','expired','cancelled') LIMIT 1""", (turn_id,))
    if outcomes & {'unknown','deferred'} or uncertain:
        return 'AVA could not determine whether this operation completed. Check the current state before retrying.'
    return TIMED_OUT


async def _timeouts():
    """Finalise turns past 220 s (and approval waits past the card lifetime) and cancel them."""
    from services import agent_client, chat_approval
    await _resumes()  # Actual completion wins the timeout boundary, including browser approvals.
    now = _now()
    rows = await asyncio.to_thread(agent_store.read, """SELECT turn_id,state FROM agent_turns
        WHERE (state IN ('admitted','running') AND admitted_at<=?) OR (state='awaiting' AND admitted_at<=?)""",
                                   (now - TURN_SECONDS, now - TURN_SECONDS - chat_approval.TTL))
    for row in rows:
        await _resumes(turn_id=row["turn_id"])  # Never let the global batch hide this turn's actual outcome.
        if await asyncio.to_thread(agent_turns.set_state, row["turn_id"], "failed", from_states=(row["state"],)):
            await asyncio.to_thread(withhold_progress, row["turn_id"])
            await asyncio.to_thread(_enqueue, row["turn_id"], "notice", await asyncio.to_thread(_timeout_text, row["turn_id"]))
            try:
                await agent_client.cancel(row["turn_id"], "timeout")
            except agent_client.AgentUnavailable:
                pass


def _skip_resume(resume_id):
    """A resume for a turn Core no longer admits is never sent; -1 marks it skipped."""
    with agent_store.store().transaction() as db:
        db.execute("UPDATE agent_resumes SET delivered_at=-1 WHERE resume_id=?", (resume_id,))


def _admit_resume(row):
    from services.agent_admission import admit
    try:
        turn, actor = agent_turns.resolve(row["turn_id"], row["investigation"], row["conversation_epoch"])
    except agent_turns.Stale:
        return False
    return admit(actor, "resume", "resume", {}, turn).allowed


async def _resumes(*, turn_id=None):
    from services import agent_client, agent_cancellation
    await agent_cancellation.deliver_cancels()
    await asyncio.to_thread(_reconcile_proposals, timeout=True, turn_id=turn_id)
    query = """SELECT r.*, t.investigation, t.conversation_epoch, a.name, a.inputs_json
        FROM agent_resumes r JOIN agent_turns t ON t.turn_id=r.turn_id
        LEFT JOIN agent_action_refs a ON a.ref_id=r.ref_id WHERE r.delivered_at IS NULL"""
    rows = await asyncio.to_thread(agent_store.read,
        query + (' AND t.turn_id=?' if turn_id is not None else '') + ' ORDER BY r.outcome_seq LIMIT 16',
        (turn_id,) if turn_id is not None else ())
    for row in rows:
        # The same admission as every other agent call site: a stale or revoked turn gets nothing.
        if not await asyncio.to_thread(_admit_resume, row):
            await asyncio.to_thread(_skip_resume, row["resume_id"])
            continue
        if row["outcome"] == "unknown":
            await asyncio.to_thread(_unknown_outcome, row)
            continue
        await asyncio.to_thread(_settle_outcome, row)
        payload = {"resume_id": row["resume_id"], "turn_id": row["turn_id"], "investigation": row["investigation"],
                   "kind": row["kind"], "ref_id": row["ref_id"], "outcome": row["outcome"], "outcome_seq": row["outcome_seq"],
                   "observe": _observation(row["ref_id"]), "postcondition": _postcondition(row["name"])}
        try:
            status, _ = await agent_client.resume(payload)
        except agent_client.AgentUnavailable:
            return
        if status == 202:
            with agent_store.store().transaction() as db:
                db.execute("UPDATE agent_resumes SET delivered_at=? WHERE resume_id=?", (_now(), row["resume_id"]))


def _settle_outcome(row):
    """executed → verification only; deferred → awaiting dispatch; anything else → active."""
    if row["outcome"] == "executed":
        agent_turns.set_investigation(row["investigation"], state="active", verify_only=1)
    elif row["outcome"] == "deferred":
        agent_turns.set_investigation(row["investigation"], state="awaiting_dispatch")
    else:
        agent_turns.set_investigation(row["investigation"], state="active")


def _observation(ref_id):
    rows = agent_store.read("SELECT state,result FROM chat_action_intents WHERE id=?", (ref_id,))
    return {"state": rows[0]["state"], "result": rows[0]["result"]} if rows else None


def _postcondition(name):
    from services import chat_actions
    action = chat_actions.ACTIONS.get(name or "")
    condition = getattr(action, "postcondition", None)
    if condition is None:
        return None
    return {"reads": list(condition.reads), "within_s": condition.within_s, "summary": condition.summary}


def _queued_actor(conversation, link_id):
    store = agent_store.store()
    with closing(store._connect()) as db:
        room = db.execute("SELECT * FROM chat_memory_rooms WHERE epoch=?", (conversation,)).fetchone()
        return None if room is None else agent_turns._actor_in(db, store, {"sender_link_id": link_id}, room)


async def _queue():
    """Admit the next queued message of each idle conversation; its replies use the delivery poll."""
    rows = await asyncio.to_thread(agent_store.read, "SELECT DISTINCT conversation FROM agent_queue")
    for row in rows:
        request, dropped = await asyncio.to_thread(agent_turns.next_queued, row["conversation"])
        if dropped:
            logging.getLogger(__name__).info("Dropped %d queued assistant requests", len(dropped))
        if not request:
            continue
        actor = await asyncio.to_thread(_queued_actor, row["conversation"], request.get("link"))
        if actor is None:
            continue
        try:
            admitted = await asyncio.to_thread(agent_turns.admit_turn, actor, row["conversation"], None, request,
                                               budget=(await asyncio.to_thread(agent_config))["budget"])
        except agent_turns.Stale:
            continue
        if isinstance(admitted, agent_turns.Admitted) and not await _post_turn(admitted.turn, request.get("text", ""),
                                                                               request.get("language")):
            await asyncio.to_thread(agent_turns.set_state, admitted.turn.turn_id, "failed")
            await asyncio.to_thread(_enqueue, admitted.turn.turn_id, "notice", DROPPED)


async def tick():
    from services import agent_revocation
    for step in (_timeouts, _resumes, agent_revocation.send, _queue):
        try:
            await step()
        except Exception:
            logging.getLogger(__name__).warning("Assistant maintenance step will retry.")


@asynccontextmanager
async def maintenance():
    """Run turn timeouts, resumes, revocations, the queue and the metrics sampler."""
    from services import agent_audit, metrics_sampler
    stop = asyncio.Event()

    def enabled():
        from services import agent_client
        from services.assistant_models import agent_enabled
        return agent_client.configured() and agent_enabled()

    async def run():
        retained = 0.0
        while not stop.is_set():
            try:
                from services import agent_cancellation
                await agent_cancellation.deliver_cancels()
                if await asyncio.to_thread(enabled):
                    await refresh_engine_version()
                    await tick()
                if _now() - retained > 3600:
                    retained = _now()
                    await asyncio.to_thread(agent_audit.retain)
            except Exception:
                logging.getLogger(__name__).warning("Assistant maintenance will retry.")
            try:
                await asyncio.wait_for(stop.wait(), timeout=5)
            except asyncio.TimeoutError:
                pass

    tasks = [asyncio.create_task(run(), name="agent-maintenance"),
             asyncio.create_task(metrics_sampler.run(stop, enabled), name="agent-metrics")]
    try:
        yield
    finally:
        stop.set()
        await asyncio.gather(*tasks, return_exceptions=True)
