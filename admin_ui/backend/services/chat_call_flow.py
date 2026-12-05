"""Native call controls reuse the existing signed account, room and card binding."""
import json
import sqlite3
from pathlib import Path

from services import chat_action_dispatch as dispatch,chat_actions,chat_approval,chat_authority,chat_links
from services.accounts import AccountStore

EDIT_FIELDS={"call_edit_"+name:name for name in ("number","greeting","message","prompt")}
CONTROLS={"call_edit","call_cancel","call_refresh","call_details","call_edit_keep",*EDIT_FIELDS}
UNAVAILABLE="This change is unavailable. Open AVA to review it."
BOOT_REFUSAL="The bot restarted. Review the call draft again before approving."


def create_tables(db):
    db.execute("""CREATE TABLE IF NOT EXISTS chat_call_reviews(
        job_id TEXT NOT NULL,version INTEGER NOT NULL,digest TEXT NOT NULL,refreshes INTEGER NOT NULL,
        scope TEXT NOT NULL,intent_id TEXT NOT NULL,PRIMARY KEY(job_id,version,digest,refreshes,scope))""")
    db.execute("""CREATE TABLE IF NOT EXISTS chat_call_edits(
        scope TEXT PRIMARY KEY,job_id TEXT NOT NULL,version INTEGER NOT NULL,digest TEXT NOT NULL,
        binding TEXT NOT NULL,expires INTEGER NOT NULL,receipt TEXT,prompt_native TEXT,ready INTEGER NOT NULL DEFAULT 0)""")
    if "field" not in {row[1] for row in db.execute("PRAGMA table_info(chat_call_edits)")}:
        db.execute("ALTER TABLE chat_call_edits ADD COLUMN field TEXT")



def decorate(card,proof,changed_field=None):
    if changed_field:
        card["card"]["fields"].append(["Changed", "Extra instruction" if changed_field=="prompt" else changed_field.title()])
    labels=(("Approve and call","confirm"),("Edit","call_edit"),("Cancel","cancel"),("Details","call_details"))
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
    db.execute("UPDATE chat_action_intents SET state='replaced',result='Previous draft replaced; review the updated card.',notice=NULL,home_pending=0,updated=? WHERE id=? AND state='draft'",
               (int(dispatch._now()),intent["id"]))
    _settle_review_in(db,intent)


def _settle_review_in(db,intent):
    now=int(dispatch._now())
    turns=db.execute("SELECT t.turn_id,t.investigation FROM agent_action_refs a JOIN agent_turns t ON t.turn_id=a.turn_id WHERE a.ref_id=? AND t.state='awaiting'",(intent["id"],)).fetchall()
    for turn in turns:
        db.execute("UPDATE agent_turns SET state='finished',finished_at=?,question=NULL,late_card=NULL WHERE turn_id=? AND state='awaiting'",(now,turn["turn_id"]))
        db.execute("UPDATE agent_investigations SET state='closed',closed_at=?,close_reason='replaced' WHERE id=? AND state='awaiting_approval'",(now,turn["investigation"]))
        db.execute("UPDATE agent_resumes SET delivered_at=coalesce(delivered_at,-1),acked_at=coalesce(acked_at,?) WHERE turn_id=?",(now,turn["turn_id"]))


def control(person,room,operation,native,proof=None):
    if operation not in CONTROLS:
        return None
    if operation=="call_edit_keep":
        return keep_edit(person,room,native=native,proof=proof)
    if operation=='call_cancel':
        kept=keep_edit(person,room,native=native,proof=proof)
        if kept is not None:
            return kept
        # N-1 callbacks already bind the explicit call_cancel action in their signed envelope.
        from services import agent_cancellation
        result=agent_cancellation.native_decision(person,room,action='cancel',native=native,
            proof={**proof,'action':'cancel'} if isinstance(proof,dict) and proof.get('action')=='confirm' else proof)
        if result:
            from services.agent_request_safety import clear_call
            clear_call(person,room)
        return ({'kind':'text','text':result['text']},None) if result else None
    from src.core import oneshot_jobs as jobs
    with chat_links._store().transaction() as db:
        create_tables(db)
        original=_original(db,person,room,native,proof,refresh=operation=="call_refresh")
        if operation in EDIT_FIELDS and original is None:
            pending=db.execute("SELECT * FROM chat_call_edits WHERE scope=?",(chat_approval._scope(person,room),)).fetchone()
            if pending and pending["ready"] and pending["prompt_native"]==native and pending["expires"]>int(dispatch._now()):
                previous=db.execute("SELECT c.native FROM chat_call_reviews r JOIN chat_decision_cards c ON c.item=r.intent_id WHERE r.job_id=? AND r.version=? AND r.digest=? AND r.scope=? AND c.action='confirm' AND c.used=0 LIMIT 1",(pending["job_id"],pending["version"],pending["digest"],chat_approval._scope(person,room))).fetchone()
                if previous:
                    original=_original(db,person,room,previous[0],proof)

        if original is None:
            return None
        card,intent,bound,job=original
        if operation=="call_details":
            from src.core.oneshot_content import agent_tools
            tools=agent_tools(jobs.agent_row(job["agent_slug"]))
            draft=job["content"]
            text="Agent: " + job["agent_slug"] + "\nSelected agent tools: " + ", ".join(tools) + "\nAutomatic before/after-call tools: off for this call. Agent inline HTTP tools: off." + "\nDelivery: " + ("Exact wording" if draft.get("verbatim") else "Natural delivery") + "\nInstructions:\n" + draft["prompt"] + ("\nExtra instruction:\n" + draft["extra_instruction"] if draft.get("extra_instruction") else "")
            from assistant.redaction import redact_for
            text=redact_for(person,text)
            if len(text.encode("utf-16-le"))//2 > 3500:
                text=text[:1200] + "\n…\nDetails shortened for chat. Open the full private draft in AVA: /ava-bot?draft=" + job["job_id"] + "#calling"
            return {"kind":"text","text":text},None
        if operation=="call_refresh" and card["expires"]>int(dispatch._now()):
            return {"kind":"text","text":"This confirmation has not expired yet. Review the current call card."},None
        args=(bound.job_id,person.on_behalf_of.id,bound.binding,bound.version,bound.content_hash)
        try:
            if operation=="call_cancel":
                jobs.cancel(*args)
                response={"kind":"text","text":"Call draft cancelled. No call was approved."}
            elif operation=="call_edit" or operation in EDIT_FIELDS:
                db.execute("INSERT OR REPLACE INTO chat_call_edits(scope,job_id,version,digest,binding,expires) VALUES(?,?,?,?,?,?)",
                           (chat_approval._scope(person,room),bound.job_id,bound.version,bound.content_hash,bound.binding,job["expires"]))
                field=EDIT_FIELDS.get(operation)
                db.execute("UPDATE chat_call_edits SET field=? WHERE scope=?",(field,chat_approval._scope(person,room)))
                if field:
                    response={"kind":"card","card":{"kind":"call_edit_fields","fields":[["Edit",f"Tell me the change to the {'extra instruction' if field=='prompt' else field}. I will preserve the other call details and show a new card for approval. Reply Cancel here or choose Keep current wording to keep the current card unchanged. Its Cancel button cancels the whole call."]],"buttons":[{"label":"Keep current wording","action":"call_edit_keep","item_id":intent["id"],"version":intent["version"],"hash":intent["digest"]}]}}
                else:
                    response={"kind":"card","card":{"kind":"call_edit_fields","fields":[["Edit","Choose Number, Greeting, Message, or Extra instruction. Reply Cancel here to keep the current card unchanged. Its Cancel button cancels the whole call."]],"buttons":[{"label":label,"action":op,"item_id":proof["id"] if proof else intent["id"],"version":intent["version"],"hash":intent["digest"]} for label,op in (("Number","call_edit_number"),("Greeting","call_edit_greeting"),("Message","call_edit_message"),("Extra instruction","call_edit_prompt"),("Keep current wording","call_edit_keep"))]}}
            else:
                job=jobs.refresh(*args)
                response=None
        except ValueError as exc:
            return {"kind":"text","text":str(exc)},None
        if operation == "call_refresh":
            _retire(db,intent)
        elif operation=="call_edit" or operation in EDIT_FIELDS:
            _settle_review_in(db,intent)
        # Store only the operation outcome; the wording and number stay in the job DB.
        db.execute("INSERT INTO assistant_actions(at,account_id,channel,kind,result) VALUES(strftime('%Y-%m-%dT%H:%M:%SZ','now'),?,?,?,?)",
                   (person.on_behalf_of.id,person.channel,"call_review","refreshed" if operation=="call_refresh" else "editing"))
    if response is not None:
        from services.agent_request_safety import clear_call
        clear_call(person,room)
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
    """Edits are interpreted by the conversational harness, never raw text interception."""
    return None


def editing_in(db,bound):
    return db.execute("SELECT 1 FROM chat_call_edits WHERE job_id=? AND version=? AND digest=? AND scope=? AND expires>?",(bound.job_id,bound.version,bound.content_hash,bound.binding,int(dispatch._now()))).fetchone() is not None


def pending_edit(person,room):
    if not chat_actions.direct(person):
        return None
    from src.core import oneshot_jobs as jobs
    with chat_links._store().transaction() as db:
        create_tables(db)
        row=db.execute("SELECT * FROM chat_call_edits WHERE scope=?",(chat_approval._scope(person,room),)).fetchone()
        if not row or not row["ready"] or row["expires"]<=int(dispatch._now()) or not _allowed(db,person) or not boot_current(person):
            return None
        job=jobs.get(row["job_id"])
        if not job or job["state"]!="draft" or job["account_id"]!=person.on_behalf_of.id or job["binding"]!=row["binding"] or (job["version"],job["content_hash"])!=(row["version"],row["digest"]):
            return None
        return {"job_id":row["job_id"],"version":row["version"],"content_hash":row["digest"],"field":row["field"],"content":job["content"]}


def keep_edit(person,room,native=None,proof=None):
    """Abort only the edit; the original approval and whole-call Cancel stay valid."""
    if not chat_actions.direct(person):
        return None
    from src.core import oneshot_jobs as jobs
    with chat_links._store().transaction() as db:
        create_tables(db)
        row=db.execute("SELECT * FROM chat_call_edits WHERE scope=?",(chat_approval._scope(person,room),)).fetchone()
        if not row or not row["ready"] or row["expires"]<=int(dispatch._now()) or not _allowed(db,person) or not boot_current(person):
            return None
        if native is not None and (not row["prompt_native"] or native!=row["prompt_native"]):
            return None
        if proof is not None:
            original=db.execute("SELECT i.id,i.version,i.digest FROM chat_call_reviews r JOIN chat_action_intents i ON i.id=r.intent_id WHERE r.job_id=? AND r.version=? AND r.digest=? AND r.scope=? AND i.state='draft' LIMIT 1",(row["job_id"],row["version"],row["digest"],row["binding"])).fetchone()
            if not original or proof!={"action":"confirm","id":original["id"],"version":original["version"],"hash":original["digest"]}:
                return None
        job=jobs.get(row["job_id"])
        if not job or job["state"]!="draft" or job["account_id"]!=person.on_behalf_of.id or job["binding"]!=row["binding"] or (job["version"],job["content_hash"])!=(row["version"],row["digest"]):
            return None
        db.execute("DELETE FROM chat_call_edits WHERE scope=? AND job_id=? AND version=?",(row["binding"],row["job_id"],row["version"]))
    from services.agent_request_safety import clear_call
    clear_call(person,room)
    return {"kind":"text","text":"Edit cancelled. The current call card is unchanged; use its Approve and call or Cancel buttons."},None


def apply_edit(person,room,inputs):
    from src.core import oneshot_jobs as jobs
    from services.chat_call_action import _bound
    from services.chat_action_dispatch import Refuse
    pending=pending_edit(person,room)
    if not pending or (inputs.job_id,inputs.version,inputs.content_hash)!=(pending["job_id"],pending["version"],pending["content_hash"]):
        return Refuse("That edit changed or expired. Open Edit on the current call card.")
    changes={"extra_instruction" if inputs.field=="prompt" else inputs.field:inputs.value}
    if inputs.field=="message":
        changes["verbatim"]=inputs.verbatim
    try:
        job=jobs.edit(inputs.job_id,person.on_behalf_of.id,chat_approval._scope(person,room),inputs.version,inputs.content_hash,changes)
    except ValueError as exc:
        return Refuse(str(exc))
    with chat_links._store().transaction() as db:
        for intent in db.execute("SELECT * FROM chat_action_intents WHERE scope=? AND name='call.place' AND state='draft'",(job["binding"],)).fetchall():
            bound=dispatch._stored_inputs(chat_actions.ACTIONS["call.place"],intent["payload"])
            if bound.job_id==job["job_id"]:
                _retire(db,intent)
        db.execute("UPDATE chat_call_edits SET version=?,digest=?,field=?,ready=0 WHERE scope=? AND job_id=? AND version=?",(job["version"],job["content_hash"],inputs.field,job["binding"],inputs.job_id,inputs.version))
    return _bound(job)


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
        if (row["state"]=="refused" and row["result"]==BOOT_REFUSAL) or (row["state"]=="replaced" and row["result"]=="Calling was updated. Request a fresh call review before approving."):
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
            edited=db.execute("SELECT field FROM chat_call_edits WHERE scope=? AND job_id=? AND version=? AND digest=? AND ready=0",(bound.binding,bound.job_id,bound.version,bound.content_hash)).fetchone()
            changed_field=edited[0] if edited else None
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
            db.execute("DELETE FROM chat_call_edits WHERE scope=? AND job_id=? AND version=?",(bound.binding,bound.job_id,bound.version))
            db.execute("INSERT INTO chat_call_reviews VALUES(?,?,?,?,?,?)",(job["job_id"],job["version"],job["content_hash"],job["refreshes"],bound.binding,proof["id"]))
            db.execute("DELETE FROM chat_call_reviews WHERE NOT EXISTS (SELECT 1 FROM chat_action_intents i WHERE i.id=chat_call_reviews.intent_id)")
        return decorate(chat_approval.make_card("action_review",fields,proof),proof,changed_field),proof
