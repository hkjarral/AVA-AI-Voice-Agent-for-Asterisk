"""Session approval of the exact chat draft, under its original live chat authority."""

import time

from services import chat_actions, chat_approval, chat_authority, chat_links
from services.accounts import AccountStore


def create_tables(db):
    db.execute("""CREATE TABLE IF NOT EXISTS chat_call_origins(
        job_id TEXT PRIMARY KEY,account_id TEXT NOT NULL,scope TEXT NOT NULL,room TEXT NOT NULL,
        link_id TEXT NOT NULL,channel TEXT NOT NULL,generation INTEGER NOT NULL,binding TEXT NOT NULL,
        created INTEGER NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS chat_call_approvals(
        job_id TEXT NOT NULL,version INTEGER NOT NULL,intent_id TEXT NOT NULL,created INTEGER NOT NULL,
        PRIMARY KEY(job_id,version))""")


def remember(person, room, job):
    with chat_links._store().transaction() as db:
        create_tables(db)
        if not chat_actions.permitted_in(db, person, chat_actions.ACTIONS["call.place"], approve=True):
            raise ValueError("Calling permission or settings changed.")
        db.execute(
            """INSERT INTO chat_call_origins(job_id,account_id,scope,room,link_id,channel,generation,binding,created)
                   VALUES(?,?,?,?,?,?,?,?,?)""",
            (
                job["job_id"],
                person.on_behalf_of.id,
                job["binding"],
                room,
                person.link_id,
                person.channel,
                person.generation,
                person.installation_binding,
                int(time.time()),
            ),
        )
        cutoff = int(time.time()) - 7 * 86400
        db.execute("DELETE FROM chat_call_origins WHERE created<?", (cutoff,))
        db.execute("DELETE FROM chat_call_approvals WHERE created<?", (cutoff,))


def origin(person, job, db):
    if not (
        person
        and person.kind == "user"
        and not person.on_behalf_of
        and person.is_admin
        and person.has("outbound.call")
        and job
        and person.id == job["account_id"]
    ):
        return None
    row = db.execute(
        """SELECT o.*,l.external_id FROM chat_call_origins o JOIN chat_links l
                     ON l.id=o.link_id AND l.account_id=o.account_id WHERE o.job_id=? AND o.account_id=?""",
        (job["job_id"], person.id),
    ).fetchone()
    if not row or row["scope"] != job["binding"]:
        return None
    actor = chat_authority._resolve(
        db, AccountStore, row["channel"], row["external_id"], None, row["generation"], row["binding"]
    )
    if (
        not actor
        or not actor.on_behalf_of.is_admin
        or not actor.has("outbound.call")
        or actor.link_id != row["link_id"]
        or chat_approval._scope(actor, row["room"]) != row["scope"]
    ):
        return None
    return actor, row["room"]


def approve(person, job_id, version, digest):
    from fastapi import HTTPException
    from services import chat_call_action, chat_action_dispatch as dispatch
    from src.core import oneshot_jobs

    entry = chat_actions.ACTIONS["call.place"]
    with chat_links._store().transaction() as db:
        job = oneshot_jobs.get(job_id)
        source = origin(person, job, db)
        if not source:
            raise HTTPException(404, "Draft unavailable.")
        actor, room = source
        if not chat_actions.permitted_in(db, actor, entry, approve=True):
            raise HTTPException(403, "Calling is disabled or your access changed.")
        if job.get("saved_prompt") == 0:
            raise HTTPException(409,"This older draft replaced the agent instructions. Request a fresh call draft with an extra instruction.")
        if job["version"] != version or job["content_hash"] != digest:
            raise HTTPException(409, "The draft changed. Reload and review its current wording.")
        existing = db.execute(
            """SELECT a.* FROM chat_call_approvals c JOIN chat_action_intents a ON a.id=c.intent_id
                              WHERE c.job_id=? AND c.version=? AND a.scope=?""",
            (job_id, version, job["binding"]),
        ).fetchone()
        if existing:
            return dispatch._card(existing)
        if job["state"] != "draft" or oneshot_jobs._clock() >= job["expires"]:
            raise HTTPException(409, "This draft has expired or is already settled.")
        bound = chat_call_action._bound(job)
        proof = dispatch._issue_bound(actor, room, entry.name, bound, db=db)
        if not proof:
            raise HTTPException(409, "Unable to prepare this approval. Check Operations before trying again.")
        row = db.execute("SELECT * FROM chat_action_intents WHERE id=?", (proof["id"],)).fetchone()
        response = dispatch._advance(db, row, actor, entry, bound)
        if response is not None:
            return response
        db.execute(
            """INSERT INTO assistant_actions(at,account_id,channel,kind,result)
                   VALUES(strftime('%Y-%m-%dT%H:%M:%SZ','now'),?,?,'approval','approved')""",
            (person.id, actor.channel),
        )
    return dispatch._dispatch(proof["id"])
