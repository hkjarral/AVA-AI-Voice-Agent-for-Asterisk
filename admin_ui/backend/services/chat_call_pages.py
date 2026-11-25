"""Delivery-proven, numbered native review of one complete frozen call draft."""

from contextlib import closing
import hashlib
import json
import re
import secrets

from services import (
    chat_action_dispatch as dispatch,
    chat_actions,
    chat_approval,
    chat_links,
)

PAGE_CHARS = 2000
MAX_PAGES = 12
CONTROLS = {"call_page_next", "call_page_retry"}
GUIDANCE = "A review page was not delivered. Use Send again on a delivered page, or reply Send pages again. Approval stays unavailable until every page arrives. Send budgets can pause delivery; wait five minutes before retrying."


def create_tables(db):
    db.execute(
        """CREATE TABLE IF NOT EXISTS chat_call_page_reviews(
        id TEXT PRIMARY KEY,scope TEXT NOT NULL,link_id TEXT NOT NULL,job_id TEXT NOT NULL,
        version INTEGER NOT NULL,digest TEXT NOT NULL,refreshes INTEGER NOT NULL,boot_id TEXT NOT NULL,
        review_hash TEXT NOT NULL,quotes TEXT NOT NULL,total INTEGER NOT NULL,expires INTEGER NOT NULL,
        final_intent TEXT,confirmation_at INTEGER,UNIQUE(scope,job_id,version,digest,refreshes,boot_id))"""
    )
    if "confirmation_at" not in {
        row[1] for row in db.execute("PRAGMA table_info(chat_call_page_reviews)")
    }:
        db.execute(
            "ALTER TABLE chat_call_page_reviews ADD COLUMN confirmation_at INTEGER"
        )
    db.execute("""CREATE TABLE IF NOT EXISTS chat_call_review_pages(
        review_id TEXT NOT NULL,number INTEGER NOT NULL,receipt TEXT,native TEXT,delivered INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(review_id,number))""")
    db.execute(
        "CREATE INDEX IF NOT EXISTS chat_call_page_receipt ON chat_call_review_pages(receipt)"
    )
    db.execute(
        """CREATE TRIGGER IF NOT EXISTS chat_call_page_delete AFTER DELETE ON chat_call_page_reviews BEGIN
        DELETE FROM chat_call_review_pages WHERE review_id=OLD.id; END"""
    )
    db.execute(
        """CREATE TRIGGER IF NOT EXISTS chat_call_page_unlink AFTER DELETE ON chat_links BEGIN
        DELETE FROM chat_call_page_reviews WHERE link_id=OLD.id; END"""
    )


def _fields(action, bound, quotes):
    from assistant.review_quotes import fields_for_chat

    return [
        ["Action", action.title],
        *action.preview(bound),
        ["Risk", action.risk],
        *fields_for_chat(quotes),
    ]


def _pages(fields):
    text = "\n\n".join(f"{key}:\n{value}" for key, value in fields)
    return [
        text[offset : offset + PAGE_CHARS] for offset in range(0, len(text), PAGE_CHARS)
    ]


def _hash(fields, digest):
    return hashlib.sha256(
        json.dumps([digest, fields], ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


def _boot(db, person):
    row = db.execute(
        "SELECT boot_id FROM chat_call_boots WHERE channel=? AND generation=? AND binding=?",
        (person.channel, person.generation, person.installation_binding),
    ).fetchone()
    return row[0] if row else None


def _valid(db, person, room, row):
    from src.core import oneshot_jobs as jobs
    from services.chat_call_action import BoundCall
    from services.chat_call_flow import _allowed, boot_current

    if (
        not row
        or not _allowed(db, person)
        or not boot_current(person)
        or row["scope"] != chat_approval._scope(person, room)
        or row["link_id"] != person.link_id
        or row["expires"] <= dispatch._now()
        or row["boot_id"] != _boot(db, person)
    ):
        return None
    job = jobs.get(row["job_id"])
    if (
        not job
        or job["state"] != "draft"
        or not job["content"]
        or job["account_id"] != person.on_behalf_of.id
        or job["binding"] != row["scope"]
        or (job["version"], job["content_hash"], job["refreshes"])
        != (row["version"], row["digest"], row["refreshes"])
    ):
        return None
    bound = BoundCall(
        job_id=job["job_id"],
        version=job["version"],
        content_hash=job["content_hash"],
        binding=job["binding"],
    )
    quotes = json.loads(row["quotes"])
    fields = _fields(chat_actions.ACTIONS["call.place"], bound, quotes)
    if (
        _hash(fields, bound.content_hash) != row["review_hash"]
        or len(_pages(fields)) != row["total"]
    ):
        return None
    return bound, quotes, _pages(fields)


def _offer(db, row, parts, number):
    db.execute(
        "INSERT OR IGNORE INTO chat_call_review_pages(review_id,number) VALUES(?,?)",
        (row["id"], number),
    )
    proof = {"item_id": row["id"], "version": row["version"], "hash": row["digest"]}
    intro = f'Page {number} of {row["total"]}. Read-only review; this page cannot approve a call.'
    if number == 1:
        intro += f' Full review: {row["total"]} pages. Open the same draft in AVA: /ava-bot?draft={row["job_id"]}#calling'
    return {
        "kind": "card",
        "card": {
            "kind": "call_review_page",
            "fields": [
                ["Review", intro],
                ["Full text", parts[number - 1]],
                ["Missing page", GUIDANCE],
            ],
            "buttons": [
                {"label": label, "action": action, **proof}
                for label, action in (
                    ("Next page", "call_page_next"),
                    ("Send again", "call_page_retry"),
                )
            ],
        },
        "_call_page": {"id": row["id"], "number": number, "hash": row["digest"]},
    }, None


def start(person, room, action, bound, fields, quotes):
    from src.core import oneshot_jobs as jobs

    parts = _pages(fields)
    if len(parts) > MAX_PAGES:
        return {
            "kind": "text",
            "text": f"This complete draft needs {len(parts)} pages, beyond the 12-page chat limit. Review the same draft in AVA: /ava-bot?draft={bound.job_id}#calling. No native confirmation was issued.",
        }, None
    with chat_links._store().transaction() as db:
        create_tables(db)
        from services.chat_call_maintenance import purge_in

        purge_in(db, int(dispatch._now()))
        job = jobs.get(bound.job_id)
        boot = _boot(db, person)
        if not job or not boot:
            return None
        db.execute(
            """INSERT OR IGNORE INTO chat_call_page_reviews(id,scope,link_id,job_id,version,digest,refreshes,boot_id,review_hash,quotes,total,expires)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                secrets.token_hex(16),
                bound.binding,
                person.link_id,
                bound.job_id,
                bound.version,
                bound.content_hash,
                job["refreshes"],
                boot,
                _hash(fields, bound.content_hash),
                json.dumps(quotes),
                len(parts),
                job["expires"],
            ),
        )
        row = db.execute(
            "SELECT * FROM chat_call_page_reviews WHERE scope=? AND job_id=? AND version=? AND digest=? AND refreshes=? AND boot_id=?",
            (
                bound.binding,
                bound.job_id,
                bound.version,
                bound.content_hash,
                job["refreshes"],
                boot,
            ),
        ).fetchone()
        checked = _valid(db, person, room, row)
        if not checked:
            return None
        return _offer(db, row, checked[2], 1)


def stage_in(db, person, room, receipt, page):
    if page is None:
        return True
    row = db.execute(
        "SELECT * FROM chat_call_page_reviews WHERE id=?", (page.get("id"),)
    ).fetchone()
    if (
        not _valid(db, person, room, row)
        or page.get("hash") != row["digest"]
        or type(page.get("number")) is not int
        or not 0 <= page["number"] <= row["total"]
        or (page["number"] == 0 and not row["final_intent"])
    ):
        return False
    db.execute(
        "INSERT OR IGNORE INTO chat_call_review_pages(review_id,number) VALUES(?,?)",
        (row["id"], page["number"]),
    )
    db.execute(
        "DELETE FROM bot_exchange_receipts WHERE receipt=(SELECT receipt FROM chat_call_review_pages WHERE review_id=? AND number=?)",
        (row["id"], page["number"]),
    )
    db.execute(
        "UPDATE chat_call_review_pages SET receipt=? WHERE review_id=? AND number=?",
        (receipt, row["id"], page["number"]),
    )
    return True


def check_in(db, person, room, receipt, *, delivered, native=None):
    exists = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_call_review_pages'"
    ).fetchone()
    if not exists:
        return True
    page = db.execute(
        "SELECT * FROM chat_call_review_pages WHERE receipt=?", (receipt,)
    ).fetchone()
    if not page:
        return True
    row = db.execute(
        "SELECT * FROM chat_call_page_reviews WHERE id=?", (page["review_id"],)
    ).fetchone()
    if not _valid(db, person, room, row):
        return False
    if delivered:
        if not isinstance(native, str) or not chat_approval.NATIVE.fullmatch(native):
            return False
        db.execute(
            "UPDATE chat_call_review_pages SET delivered=1,native=? WHERE review_id=? AND number=?",
            (native, row["id"], page["number"]),
        )
        return True
    from services import chat_feed_pacing as pacing

    return pacing.reserve(
        db,
        {
            "link_id": person.link_id,
            "channel": person.channel,
            "binding": person.installation_binding,
        },
        int(dispatch._now()),
        individual=False,
    )


def advance(person, room, receipt):
    """Only an accepted delivered receipt can request the next native envelope."""
    with chat_links._store().transaction() as db:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_call_review_pages'"
        ).fetchone():
            return None
        page = db.execute(
            "SELECT * FROM chat_call_review_pages WHERE receipt=? AND delivered=1",
            (receipt,),
        ).fetchone()
        if not page or page["number"] == 0:
            return None
        row = db.execute(
            "SELECT * FROM chat_call_page_reviews WHERE id=?", (page["review_id"],)
        ).fetchone()
        checked = _valid(db, person, room, row)
        if not checked:
            return None
        done = {
            entry[0]
            for entry in db.execute(
                "SELECT number FROM chat_call_review_pages WHERE review_id=? AND delivered=1",
                (row["id"],),
            )
        }
        missing = next(
            (number for number in range(1, row["total"] + 1) if number not in done),
            None,
        )
        if missing:
            return _offer(db, row, checked[2], missing)
    return _confirmation(person, room, row, checked)


def _confirmation(person, room, row, checked):
    from services.chat_call_flow import issue_card

    bound, quotes, _ = checked
    fields = [
        ["Action", "Place an outbound call"],
        [
            "Full review",
            f'You are approving the full text shown in pages 1 to {row["total"]}.',
        ],
        ["Draft", bound.job_id],
        ["Version", str(bound.version)],
        [
            "Review limit",
            "Confirmation lasts up to ten minutes; the original 30-minute draft expiry still applies.",
        ],
    ]
    with chat_links._store().transaction() as db:
        current = db.execute(
            "SELECT * FROM chat_call_page_reviews WHERE id=?", (row["id"],)
        ).fetchone()
        if not _valid(db, person, room, current):
            return None
        count = db.execute(
            "SELECT count(*) FROM chat_call_review_pages WHERE review_id=? AND number>0 AND delivered=1",
            (row["id"],),
        ).fetchone()[0]
        if count != current["total"]:
            return {"kind": "text", "text": GUIDANCE}, None
        if (
            current["confirmation_at"] is not None
            and current["confirmation_at"] + 600 <= dispatch._now()
        ):
            return {
                "kind": "text",
                "text": f"Confirmation expired. Review the same draft in AVA: /ava-bot?draft={bound.job_id}#calling, or request a fresh call draft.",
            }, None
        from services import chat_feed_pacing as pacing

        if not pacing.budget(
            db,
            {
                "link_id": person.link_id,
                "channel": person.channel,
                "binding": person.installation_binding,
            },
            int(dispatch._now()),
        ).available:
            return {
                "kind": "text",
                "text": "All review pages arrived. Confirmation is paused by the send budget. Wait five minutes, then use Send again on a page. No call has been approved.",
            }, None
        started = (
            current["confirmation_at"]
            if current["confirmation_at"] is not None
            else int(dispatch._now())
        )
        db.execute(
            "UPDATE chat_call_page_reviews SET confirmation_at=? WHERE id=?",
            (started, row["id"]),
        )
        intent_id = current["final_intent"]
        if (
            intent_id is None
            and db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='chat_call_reviews'"
            ).fetchone()
        ):
            marker = db.execute(
                "SELECT intent_id FROM chat_call_reviews WHERE job_id=? AND version=? AND digest=? AND refreshes=? AND scope=?",
                (
                    row["job_id"],
                    row["version"],
                    row["digest"],
                    row["refreshes"],
                    row["scope"],
                ),
            ).fetchone()
            if marker:
                intent_id = marker[0]
                db.execute(
                    "UPDATE chat_call_page_reviews SET final_intent=? WHERE id=?",
                    (intent_id, row["id"]),
                )
        if intent_id:
            intent = db.execute(
                "SELECT * FROM chat_action_intents WHERE id=?", (intent_id,)
            ).fetchone()
            if (
                not intent
                or intent["state"] != "draft"
                or intent["deadline"] <= dispatch._now()
            ):
                return {
                    "kind": "text",
                    "text": f"Confirmation expired. Review the same draft in AVA: /ava-bot?draft={bound.job_id}#calling, or request a fresh call draft.",
                }, None
            proof = {
                "action": "confirm",
                "id": intent["id"],
                "version": intent["version"],
                "hash": intent["digest"],
            }
            from services.chat_call_flow import decorate

            card = decorate(
                chat_approval.make_card("action_review", fields, proof), proof
            )
            card["_call_page"] = {"id": row["id"], "number": 0, "hash": row["digest"]}
            return card, proof
    result = issue_card(
        person, room, chat_actions.ACTIONS["call.place"], bound, fields, quotes
    )
    if result and result[1]:
        with chat_links._store().transaction() as db:
            db.execute(
                "UPDATE chat_action_intents SET deadline=min(deadline,?,?) WHERE id=?",
                (row["expires"], started + 600, result[1]["id"]),
            )
            db.execute(
                "UPDATE chat_call_page_reviews SET final_intent=? WHERE id=?",
                (result[1]["id"], row["id"]),
            )
        result[0]["_call_page"] = {"id": row["id"], "number": 0, "hash": row["digest"]}
    return result


def control(person, room, operation, native, proof=None):
    if operation not in CONTROLS:
        return None
    with chat_links._store().transaction() as db:
        create_tables(db)
        if proof:
            row = db.execute(
                "SELECT * FROM chat_call_page_reviews WHERE id=? AND version=? AND digest=?",
                (proof.get("id"), proof.get("version"), proof.get("hash")),
            ).fetchone()
        else:
            rows = db.execute(
                """SELECT r.* FROM chat_call_page_reviews r JOIN chat_call_review_pages p ON p.review_id=r.id
                WHERE r.scope=? AND p.native=? LIMIT 2""",
                (chat_approval._scope(person, room), native),
            ).fetchall()
            row = rows[0] if len(rows) == 1 else None
        checked = _valid(db, person, room, row)
        if not checked:
            return None
        delivered = db.execute(
            "SELECT 1 FROM chat_call_review_pages WHERE review_id=? AND native=? AND delivered=1",
            (row["id"], native),
        ).fetchone()
        if not delivered:
            return {"kind": "text", "text": GUIDANCE}, None
        done = {
            entry[0]
            for entry in db.execute(
                "SELECT number FROM chat_call_review_pages WHERE review_id=? AND delivered=1",
                (row["id"],),
            )
        }
        missing = next(
            (number for number in range(1, row["total"] + 1) if number not in done),
            None,
        )
        if missing:
            return _offer(db, row, checked[2], missing)
    return _confirmation(person, room, row, checked)


def typed(person, room, text):
    if text.strip().casefold() not in {"send pages again", "send page again"}:
        return None
    with chat_links._store().transaction() as db:
        create_tables(db)
        rows = db.execute(
            "SELECT * FROM chat_call_page_reviews WHERE scope=? AND expires>? ORDER BY rowid DESC LIMIT 1",
            (chat_approval._scope(person, room), dispatch._now()),
        ).fetchall()
        if not rows:
            return None
        row = rows[0]
        checked = _valid(db, person, room, row)
        if not checked:
            return None
        done = {
            entry[0]
            for entry in db.execute(
                "SELECT number FROM chat_call_review_pages WHERE review_id=? AND delivered=1",
                (row["id"],),
            )
        }
        missing = next(
            (number for number in range(1, row["total"] + 1) if number not in done),
            None,
        )
        if missing:
            return _offer(db, row, checked[2], missing)
    return _confirmation(person, room, row, checked)


def receipt_response(person, room, offer):
    from services import bot_control

    response, proof = offer
    turn = chat_approval.begin_turn(person, room)
    receipt = bot_control.issue_receipt(
        person,
        room,
        turn=turn,
        decision=proof,
        call_page=response.pop("_call_page", None),
    )
    return {**response, "receipt": receipt} if receipt else None
