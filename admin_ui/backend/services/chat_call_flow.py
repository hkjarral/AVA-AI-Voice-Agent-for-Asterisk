"""Native call controls reuse the existing signed account, room and card binding."""
import json
import sqlite3
from pathlib import Path

from services import chat_action_dispatch as dispatch,chat_actions,chat_approval,chat_authority,chat_links
from services.accounts import AccountStore

CONTROLS={"call_edit","call_cancel","call_refresh"}
UNAVAILABLE="This change is unavailable. Open AVA to review it."
BOOT_REFUSAL="The bot restarted. Review the call draft again before approving."


def create_tables(db):
    db.execute("""CREATE TABLE IF NOT EXISTS chat_call_reviews(
        job_id TEXT NOT NULL,version INTEGER NOT NULL,digest TEXT NOT NULL,refreshes INTEGER NOT NULL,
        scope TEXT NOT NULL,intent_id TEXT NOT NULL,PRIMARY KEY(job_id,version,digest,refreshes,scope))""")
    db.execute("""CREATE TABLE IF NOT EXISTS chat_call_edits(
        scope TEXT PRIMARY KEY,job_id TEXT NOT NULL,version INTEGER NOT NULL,digest TEXT NOT NULL,
        binding TEXT NOT NULL,expires INTEGER NOT NULL,receipt TEXT,prompt_native TEXT,ready INTEGER NOT NULL DEFAULT 0)""")


def decorate(card,proof):
    labels=(("Approve and call","confirm"),("Edit wording","call_edit"),("Cancel","cancel"))
    card["card"]["fields"].append(["Confirmation", "After 10 minutes, reply Refresh to this card for a new confirmation. Drafts expire after 30 minutes; two refreshes maximum."])
    card["card"]["buttons"]=[{"label":label,"action":action,"item_id":proof["id"],
                              "version":proof["version"],"hash":proof["hash"]} for label,action in labels]
    return card


def _allowed(db,person):
    action=chat_actions.ACTIONS.get("call.place")
    return (action is not None and chat_actions.direct(person) and person.has("outbound.call")
            and chat_authority.current_in(db,AccountStore,person)
            and chat_actions.permitted_in(db,person,action,approve=True))


def _original(db,person,room,native,proof,*,refresh=False):
    if not _allowed(db,person) or not isinstance(native,str) or not chat_approval.NATIVE.fullmatch(native):
        return None
    rows=db.execute("""SELECT * FROM chat_decision_cards WHERE scope=? AND action='confirm'
                       AND native=? AND used=0 LIMIT 2""",(chat_approval._scope(person,room),native)).fetchall()
    if len(rows)!=1:
        return None
    card=rows[0]
    ref={"action":"confirm","id":card["item"],"version":card["version"],"hash":card["digest"]}
    if proof is not None and proof!=ref:
        return None
    found=dispatch._bound(db,person,room,ref,allow_expired=refresh)
    if found is None:
        return None
    intent,action,bound=found
    if action.name!="call.place" or intent["state"]!="draft":
        return None
    if not refresh and card["expires"]<=int(dispatch._now()):
        return None
    from src.core import oneshot_jobs as jobs
    try:
        job=jobs.get(bound.job_id)
    except (ValueError,OSError,sqlite3.Error):
        return None
    if (not job or job["account_id"]!=person.on_behalf_of.id or job["binding"]!=chat_approval._scope(person,room)
            or (job["version"],job["content_hash"],job["binding"])!=(bound.version,bound.content_hash,bound.binding)
            or job["state"]!="draft" or int(jobs._clock())>=job["expires"]):
        return None
    return card,intent,bound,job


def _retire(db,intent):
    db.execute("UPDATE chat_decision_cards SET used=1 WHERE item=? AND action='confirm'",(intent["id"],))
    db.execute("UPDATE chat_action_intents SET state='refused',result='Call review replaced or cancelled.',updated=? WHERE id=? AND state='draft'",
               (int(dispatch._now()),intent["id"]))


def control(person,room,operation,native,proof=None):
    if operation not in CONTROLS:
        return None
    if operation=='call_cancel':
        # N-1 callbacks already bind the explicit call_cancel action in their signed envelope.
        from services import agent_cancellation
        result=agent_cancellation.native_decision(person,room,action='cancel',native=native,
            proof={**proof,'action':'cancel'} if isinstance(proof,dict) and proof.get('action')=='confirm' else proof)
        return ({'kind':'text','text':result['text']},None) if result else None
    from src.core import oneshot_jobs as jobs
    with chat_links._store().transaction() as db:
        create_tables(db)
        original=_original(db,person,room,native,proof,refresh=operation=="call_refresh")
        if original is None:
            return None
        card,intent,bound,job=original
        if operation=="call_refresh" and card["expires"]>int(dispatch._now()):
            return {"kind":"text","text":"This confirmation has not expired yet. Review the current call card."},None
        args=(bound.job_id,person.on_behalf_of.id,bound.binding,bound.version,bound.content_hash)
        try:
            if operation=="call_cancel":
                jobs.cancel(*args)
                response={"kind":"text","text":"Call draft cancelled. No call was approved."}
            elif operation=="call_edit":
                db.execute("INSERT OR REPLACE INTO chat_call_edits(scope,job_id,version,digest,binding,expires) VALUES(?,?,?,?,?,?)",
                           (chat_approval._scope(person,room),bound.job_id,bound.version,bound.content_hash,bound.binding,job["expires"]))
                response={"kind":"text","text":"Send the replacement message wording exactly as you want it spoken. The number stays the same; review the new call card before approving."}
            else:
                job=jobs.refresh(*args)
                response=None
        except ValueError as exc:
            return {"kind":"text","text":str(exc)},None
        _retire(db,intent)
        # Store only the operation outcome; the wording and number stay in the job DB.
        db.execute("INSERT INTO assistant_actions(at,account_id,channel,kind,result) VALUES(strftime('%Y-%m-%dT%H:%M:%SZ','now'),?,?,'approval','rejected')",
                   (person.on_behalf_of.id,person.channel))
    if response is not None:
        return response,None
    from services.chat_call_action import for_bound
    document=json.loads(intent["payload"])
    quotes=document.get("operator_quotes",{}) if isinstance(document,dict) else {}
    return for_bound(person,room,job,operator_quotes=quotes)


def bind_edit_receipt(person,room,receipt):
    with chat_links._store().transaction() as db:
        create_tables(db)
        db.execute("UPDATE chat_call_edits SET receipt=? WHERE scope=? AND ready=0",
                   (chat_approval._receipt(receipt),chat_approval._scope(person,room)))


def edit_delivered_in(db,person,room,digest,native):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_call_edits'").fetchone():
        return
    db.execute("UPDATE chat_call_edits SET ready=1,prompt_native=? WHERE scope=? AND receipt=? AND expires>?",
               (native,chat_approval._scope(person,room),digest,int(dispatch._now())))


def accept_edit(person,room,text,reply_to=None):
    from src.core import oneshot_jobs as jobs
    from services.chat_conversation import ordinary_operator_text
    with chat_links._store().transaction() as db:
        create_tables(db)
        scope=chat_approval._scope(person,room)
        row=db.execute("SELECT * FROM chat_call_edits WHERE scope=?",(scope,)).fetchone()
        if not row:
            return None
        if not _allowed(db,person) or row["expires"]<=int(jobs._clock()):
            db.execute("DELETE FROM chat_call_edits WHERE scope=?",(scope,))
            return ({"kind":"text","text":"That call draft changed or expired. Request a fresh call draft."},None)
        if not row["ready"] or (reply_to is not None and reply_to!=row["prompt_native"]):
            return ({"kind":"text","text":"Reply to the current edit prompt after it is delivered."},None)
        if not ordinary_operator_text(text) or not 0<len(text)<=400:
            return ({"kind":"text","text":"Send replacement message wording of 1–400 characters without credentials or commands."},None)
        try:
            job=jobs.edit(row["job_id"],person.on_behalf_of.id,row["binding"],row["version"],row["digest"],{"message":text})
        except ValueError as exc:
            return ({"kind":"text","text":str(exc)},None)
        db.execute("DELETE FROM chat_call_edits WHERE scope=?",(scope,))
    from services.chat_call_action import for_bound
    return for_bound(person,room,job,operator_quotes={"inputs.message":text})


def result_for_intent(row,person):
    """Called only with an actor freshly resolved against this exact saved intent."""
    if (not chat_actions.direct(person) or not person.on_behalf_of.is_admin or not person.has("outbound.call")
            or row["name"]!="call.place" or row["account_id"]!=person.on_behalf_of.id
            or row["scope"]!=chat_approval._scope(person,row["room"])
            or row["digest"]!=dispatch._digest(row["name"],row["version"],row["payload"])):
        return None
    try:
        entry=chat_actions.ACTIONS["call.place"]
        bound=dispatch._stored_inputs(entry,row["payload"])
        from src.core import oneshot_jobs as jobs
        job=jobs.get(bound.job_id)
        if not job or job["account_id"]!=person.on_behalf_of.id or job["binding"]!=row["scope"]:
            return None
        if row["state"]=="refused" and row["result"]==BOOT_REFUSAL:
            return dispatch._card(row)
        if (job["version"],job["content_hash"])!=(bound.version,bound.content_hash):
            return None
        from services.chat_call_results import result_card
        return result_card(bound.job_id,person)
    except (ValueError,TypeError,KeyError,OSError,sqlite3.Error):
        return None


def result_for_native(person,room,native,proof=None):
    with chat_links._store().transaction() as db:
        if not chat_authority.current_in(db,AccountStore,person):
            return None
        rows=db.execute("SELECT * FROM chat_decision_cards WHERE scope=? AND native=? AND action='confirm' LIMIT 2",
                        (chat_approval._scope(person,room),native)).fetchall()
        if len(rows)!=1:
            return None
        card=rows[0]
        ref={"action":"confirm","id":card["item"],"version":card["version"],"hash":card["digest"]}
        if proof is not None and proof!=ref:
            return None
        found=dispatch._bound(db,person,room,ref)
        return result_for_intent(found[0],person) if found else None


def check_boot_order_in(db,channel,generation,installation_binding,boot_id,order_ns=None):
    key=(channel,generation,installation_binding)
    if db.execute('SELECT 1 FROM chat_retired_boots WHERE channel=? AND generation=? AND binding=? AND boot_id=?',(*key,boot_id)).fetchone():
        raise ValueError('retired channel boot')
    if order_ns is None:
        return True
    if type(order_ns) is not int or not 0<=order_ns<2**63:
        raise ValueError('invalid verified channel order')
    floor=db.execute('SELECT timestamp_ns FROM chat_boot_orders WHERE channel=? AND generation=? AND binding=?',key).fetchone()
    if floor:
        current=db.execute('SELECT boot_id FROM chat_call_boots WHERE channel=? AND generation=? AND binding=?',key).fetchone()
        if order_ns<floor[0] or (order_ns==floor[0] and current and current[0]!=boot_id):
            raise ValueError('stale channel health')
        if order_ns==floor[0]:
            return False
    return True


def observe_boot_in(db,channel,generation,installation_binding,boot_id,now,ready=True,order_ns=None):
    """A verified adapter heartbeat fences approvals from an earlier bot process."""
    db.execute("""CREATE TABLE IF NOT EXISTS chat_call_boots(
        channel TEXT NOT NULL,generation INTEGER NOT NULL,binding TEXT NOT NULL,
        boot_id TEXT NOT NULL,last_seen INTEGER NOT NULL,ready INTEGER NOT NULL,
        PRIMARY KEY(channel,generation,binding))""")
    key=(channel,generation,installation_binding)
    if not check_boot_order_in(db,*key,boot_id,order_ns):
        return
    previous=db.execute("SELECT boot_id FROM chat_call_boots WHERE channel=? AND generation=? AND binding=?",key).fetchone()
    if previous is not None and previous[0]!=boot_id:
        from services.agent_card_recovery import retire_boot_in
        retire_boot_in(db,*key,previous[0])
        from services.agent_card_recovery import settle_drafts_in, consume_legacy_in, retire_origin_cards_in
        from src.core import oneshot_jobs as jobs
        action=chat_actions.ACTIONS.get("call.place")
        # Call dispatch has an additional boot-epoch fence: approvals not yet
        # claimed by the engine must be reviewed again after channel replacement.
        # Discover scopes from all current-installation call intents, not only
        # draft-card provenance. Claimed/dialling attempts retain their records.
        intents=db.execute("""SELECT * FROM chat_action_intents WHERE channel=? AND generation=? AND binding=?
            AND name='call.place'""",key).fetchall()
        scoped={}
        for intent in intents:
            try:
                bound=dispatch._stored_inputs(action,intent['payload'])
            except (ValueError,TypeError):
                continue
            if bound.binding==intent['scope']:
                scoped.setdefault(bound.binding,[]).append((intent,bound))
        consume_legacy_in(db,channel,generation,installation_binding,now)
        settle_drafts_in(db,bindings=[installation_binding],now=now,boot=(*key,previous[0]))
        retire_origin_cards_in(db,(*key,previous[0]))
        for scope,entries in scoped.items():
            jobs.reset_unclaimed(scope)
            for intent,bound in entries:
                if intent['state']=='draft':
                    # Never-approved calls close silently; retain their draft truth.
                    db.execute("UPDATE chat_decision_cards SET used=1,expires=0 WHERE item=? AND scope=? AND version=? AND digest=? AND action='confirm'",
                               (intent['id'],scope,intent['version'],intent['digest']))
                    continue
                if intent['state'] not in ('reserved','deferred','dispatching','observing'):
                    continue
                job=jobs.get(bound.job_id)
                if job and job['binding']==scope and job['state']=='draft' and job.get('claimed') is None:
                    db.execute("UPDATE chat_decision_cards SET used=1,expires=0 WHERE item=? AND action='confirm'",(intent['id'],))
                    db.execute("""UPDATE chat_action_intents SET state='refused',home_pending=0,notice='due',
                        result='The bot restarted. Review the call draft again before approving.',updated=?
                        WHERE id=? AND state IN ('reserved','deferred','dispatching','observing')""",(now,intent['id']))
    db.execute("""INSERT INTO chat_call_boots VALUES(?,?,?,?,?,?) ON CONFLICT(channel,generation,binding)
        DO UPDATE SET boot_id=excluded.boot_id,last_seen=excluded.last_seen,ready=excluded.ready""",(*key,boot_id,now,int(bool(ready))))
    if order_ns is not None:
        db.execute("""INSERT INTO chat_boot_orders VALUES(?,?,?,?) ON CONFLICT(channel,generation,binding)
            DO UPDATE SET timestamp_ns=max(timestamp_ns,excluded.timestamp_ns)""",(*key,order_ns))


def boot_current(person):
    # This read also runs during dispatch's accounts transaction. Do not reopen
    # AccountStore (which performs schema writes) from that safety check.
    from contextlib import closing
    from services.accounts import account_db_path
    try:
        with closing(sqlite3.connect(Path(account_db_path()).resolve().as_uri()+"?mode=ro",uri=True,timeout=1)) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_call_boots'").fetchone():
                return False
            row=db.execute("SELECT ready,last_seen FROM chat_call_boots WHERE channel=? AND generation=? AND binding=?",
                           (person.channel,person.generation,person.installation_binding)).fetchone()
            return bool(row and row[0] and 0<=dispatch._now()-row[1]<=45)
    except (OSError,sqlite3.Error):
        return False


def review_existing(person,room,text):
    import re
    match=re.fullmatch(r"/?(?:call review|review call)\s+([a-f0-9]{32})",text.strip(),re.I)
    if not match:
        return None
    from src.core import oneshot_jobs as jobs
    from services.chat_call_action import for_bound
    job=jobs.get(match.group(1))
    if (not job or job["account_id"]!=person.on_behalf_of.id or job["binding"]!=chat_approval._scope(person,room)
            or job["state"]!="draft" or jobs._clock()>=job["expires"]):
        return ({"kind":"text","text":"That call draft is unavailable in this chat or has expired. Request a fresh call draft."},None)
    with chat_links._store().transaction() as db:
        create_tables(db)
        if not _allowed(db,person):
            return None
        marker=_review_marker(db,person,room,job)
        original=None
        if marker:
            intent=db.execute("SELECT * FROM chat_action_intents WHERE id=?",(marker["intent_id"],)).fetchone()
            if intent and intent["deadline"]>int(dispatch._now()):
                return ({"kind":"text","text":"Use the current confirmation card. It already contains this exact call draft."},None)
            card=db.execute("SELECT * FROM chat_decision_cards WHERE item=? AND scope=? AND used=0 AND native IS NOT NULL LIMIT 1",
                            (marker["intent_id"],job["binding"])).fetchone()
            if card:
                original=(card["native"],{"action":"confirm","id":card["item"],"version":card["version"],"hash":card["digest"]})
    if original:
        return control(person,room,"call_refresh",*original)
    if marker:
        return ({"kind":"text","text":"The current confirmation is unavailable. Request a fresh call draft."},None)
    return for_bound(person,room,job)


def _review_marker(db,person,room,job):
    return db.execute("SELECT * FROM chat_call_reviews WHERE job_id=? AND version=? AND digest=? AND refreshes=? AND scope=?",
                      (job["job_id"],job["version"],job["content_hash"],job["refreshes"],chat_approval._scope(person,room))).fetchone()


def issue_card(person,room,action,bound,fields,quotes):
    """The kernel fence covers retire, issue and its unique confirmation marker."""
    from src.core import oneshot_jobs as jobs
    with dispatch._execution_lock(bound.job_id) as acquired:
        if not acquired:
            return ({"kind":"text","text":"A call review is already being prepared. Use its current confirmation card."},None)
        job=jobs.get(bound.job_id)
        if (not job or job["state"]!="draft" or jobs._clock()>=job["expires"]
                or (job["version"],job["content_hash"],job["binding"])!=(bound.version,bound.content_hash,bound.binding)):
            return None
        with chat_links._store().transaction() as db:
            create_tables(db)
            if not _allowed(db,person):
                return None
            if _review_marker(db,person,room,job):
                return ({"kind":"text","text":"Use the current confirmation card. If it has expired, reply Refresh to that card."},None)
            for row in db.execute("SELECT * FROM chat_action_intents WHERE scope=? AND name='call.place' AND state='draft'",(bound.binding,)).fetchall():
                previous=dispatch._stored_inputs(action,row["payload"])
                if previous.job_id==bound.job_id:
                    _retire(db,row)
        proof=dispatch._issue_bound(person,room,action.name,bound,operator_quotes=quotes)
        if not proof:
            return None
        with chat_links._store().transaction() as db:
            db.execute("INSERT INTO chat_call_reviews VALUES(?,?,?,?,?,?)",(job["job_id"],job["version"],job["content_hash"],job["refreshes"],bound.binding,proof["id"]))
            db.execute("DELETE FROM chat_call_reviews WHERE NOT EXISTS (SELECT 1 FROM chat_action_intents i WHERE i.id=chat_call_reviews.intent_id)")
        return decorate(chat_approval.make_card("action_review",fields,proof),proof),proof
