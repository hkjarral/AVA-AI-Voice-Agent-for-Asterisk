"""Bounded accounts-side expiry for call review copies and typed source quotes."""

import json

from services import chat_action_dispatch as dispatch, chat_links
from src.core.oneshot_jobs import PRIVATE_TTL

REVIEW_BATCH = 32
INTENT_BATCH = 64
ORPHAN_BATCH = 128
EXPIRED_RESULT = "Private call details expired. The minimal recorded outcome remains available in AVA."


def _marks(values):
    return ",".join("?" for _ in values)


def purge_in(db, now):
    tables = {
        row[0]
        for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    removed = 0
    if "chat_call_page_reviews" in tables:
        ids = [
            row[0]
            for row in db.execute(
                "SELECT id FROM chat_call_page_reviews WHERE expires<=? ORDER BY expires,id LIMIT ?",
                (now, REVIEW_BATCH),
            )
        ]
        if ids:
            marks = _marks(ids)
            if "chat_call_review_pages" in tables:
                # Retire outstanding delivery receipts before deleting their page
                # owners; normal review parents have at most twelve pages.
                if "bot_exchange_receipts" in tables:
                    db.execute(
                        f"DELETE FROM bot_exchange_receipts WHERE receipt IN (SELECT receipt FROM chat_call_review_pages WHERE review_id IN ({marks}))",
                        ids,
                    )
                db.execute(
                    f"DELETE FROM chat_call_review_pages WHERE review_id IN ({marks})",
                    ids,
                )
            db.execute(f"DELETE FROM chat_call_page_reviews WHERE id IN ({marks})", ids)
            removed = len(ids)
    if "chat_call_review_pages" in tables and "chat_call_page_reviews" in tables:
        db.execute(
            """DELETE FROM chat_call_review_pages WHERE rowid IN (
            SELECT p.rowid FROM chat_call_review_pages p WHERE NOT EXISTS
            (SELECT 1 FROM chat_call_page_reviews r WHERE r.id=p.review_id) LIMIT ?)""",
            (ORPHAN_BATCH,),
        )
    if "chat_call_edits" in tables:
        db.execute(
            "DELETE FROM chat_call_edits WHERE rowid IN (SELECT rowid FROM chat_call_edits WHERE expires<=? LIMIT ?)",
            (now, INTENT_BATCH),
        )
    scrubbed = 0
    if "chat_action_intents" in tables:
        from services.chat_actions import ACTIONS

        action = ACTIONS.get("call.place")
        rows = db.execute(
            """SELECT * FROM chat_action_intents WHERE name='call.place' AND created<=?
            AND (payload LIKE '%"operator_quotes"%' OR result!=?) ORDER BY created,id LIMIT ?""",
            (now - PRIVATE_TTL, EXPIRED_RESULT, INTENT_BATCH),
        ).fetchall()
        for row in rows:
            try:
                # The validated bound model contains only opaque job authority;
                # never preserve an unrecognized payload field as private text.
                inputs = dispatch._stored_inputs(action, row["payload"]).model_dump(
                    mode="json"
                )
            except (ValueError, TypeError, AttributeError):
                inputs = {}
            payload = json.dumps(
                inputs, sort_keys=True, separators=(",", ":"), allow_nan=False
            )
            state = (
                row["state"]
                if row["state"] in {"done", "refused", "expired", "unknown", "cancelled", "replaced"}
                else "unknown"
            )
            db.execute(
                "UPDATE chat_action_intents SET payload=?,digest=?,result=?,state=? WHERE id=?",
                (
                    payload,
                    dispatch._digest(row["name"], row["version"], payload),
                    EXPIRED_RESULT,
                    state,
                    row["id"],
                ),
            )
            if "chat_decision_cards" in tables:
                db.execute(
                    "UPDATE chat_decision_cards SET used=1 WHERE item=? AND action='confirm'",
                    (row["id"],),
                )
            scrubbed += 1
    return {"reviews": removed, "intents": scrubbed}


def purge(*, now=None):
    from services.admin_state import configured_state_dir
    from services.chat_call_request import purge_pending

    purge_pending()
    root = configured_state_dir()
    if root is None or not (root / "accounts.db").is_file():
        return {"reviews": 0, "intents": 0}
    with chat_links._store().transaction() as db:
        return purge_in(db, int(dispatch._now() if now is None else now))
