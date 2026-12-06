"""Offer existing reviewed actions for a still-open call failure in a direct chat."""

import hashlib
import hmac
import re
import sqlite3
import time
from contextlib import closing

from services import call_feed_actions, chat_actions, chat_authority, chat_links
from services import chat_operator_notices as notices

_clock = time.time
OPTIONS = {
    "switch": ("engine.switch", "Review backup engine"),
    "restart": ("service.restart", "Review AI engine restart"),
}
UNAVAILABLE = (
    "This alert action is no longer available. Check the open incident on AVA Home."
)


def _reference(link, source, seq, anchor, operation):
    fields = ("agent_failing", link, source, str(seq), anchor, operation)
    return hashlib.sha256("\0".join(fields).encode()).hexdigest()[:32]


def _can_offer(db, actor, name):
    action = chat_actions.ACTIONS[name]
    return chat_actions._available(
        db, actor, action, actor.external_id
    ) and chat_actions.permitted_in(db, actor, action, approve=True)


def _subject(source_id, sequence, anchor, now):
    try:
        with notices._source_reader() as source:
            if source is None or notices._source(source)[0] != source_id:
                return None
            row = source.execute(
                """SELECT t.alert_id,t.phase,a.subject FROM chat_alert_transitions t
                JOIN alerts a ON a.id=t.alert_id WHERE t.seq=? AND t.phase='opened'
                AND a.kind='agent_failing' AND a.state IN ('open','acknowledged')
                AND t.at>? AND t.at<=?""",
                (sequence, now - 600, now),
            ).fetchone()
            if (
                row
                and notices._anchor(row) == anchor
                and re.fullmatch(r"[a-z0-9_]{1,64}", row["subject"])
            ):
                return row["subject"]
    except (OSError, ValueError, TypeError, sqlite3.Error):
        pass
    return None


def card(db, actor, proof, now, text):
    if proof["alert_kind"] in {"callback_requested", "unanswered_transfer"}:
        from services import chat_alert_history_details
        return chat_alert_history_details.offer(db, actor, proof, now, text)
    if proof["alert_kind"] != "agent_failing" or proof["phase"] != "opened":
        return None
    options = [
        (key, label)
        for key, (name, label) in OPTIONS.items()
        if _can_offer(db, actor, name)
    ]
    if not options or not _subject(
        proof["source_id"], proof["seq"], proof["anchor"], now
    ):
        return None
    return {
        "kind": "operator_alert",
        "fields": [["Calls failing", text]],
        "buttons": [
            call_feed_actions.button(
                "alert_" + key,
                label,
                _reference(
                    actor.link_id,
                    proof["source_id"],
                    proof["seq"],
                    proof["anchor"],
                    key,
                ),
            )
            for key, label in options
        ],
    }


def is_command(command):
    return command.strip().lower().removeprefix("/").split(maxsplit=1)[:1] == [
        "alertreview"
    ]


def review(actor, room, command, *, now=None):
    if not is_command(command):
        return None
    unavailable = ({"kind": "text", "text": UNAVAILABLE}, None)
    match = re.fullmatch(
        r"/?alertreview (switch|restart) ([0-9a-f]{32})", command.strip(), re.IGNORECASE
    )
    if not match or not notices.recipient(actor):
        return unavailable
    operation, token = match[1].lower(), match[2]
    name = OPTIONS[operation][0]
    store = chat_links._store()
    with closing(store._connect()) as db:
        if not chat_authority.current_in(db, store, actor) or not _can_offer(
            db, actor, name
        ):
            return unavailable
        cursor = db.execute(
            """SELECT source_id,seq,anchor,muted FROM chat_operator_notice_cursor
            WHERE link_id=? AND kind='agent_failing'""",
            (actor.link_id,),
        ).fetchone()
        if (
            not cursor
            or cursor["muted"]
            or not cursor["anchor"]
            or not notices.enabled(db, "agent_failing")
        ):
            return unavailable
        expected = _reference(
            actor.link_id,
            cursor["source_id"],
            cursor["seq"],
            cursor["anchor"],
            operation,
        )
        if not hmac.compare_digest(token, expected):
            return unavailable
        subject = _subject(
            cursor["source_id"],
            cursor["seq"],
            cursor["anchor"],
            _clock() if now is None else now,
        )
    if subject is None:
        return unavailable
    inputs = (
        {"service": "ai_engine"} if operation == "restart" else {"agents": [subject]}
    )
    # request() only prepares the standard bound card and checks the current policy again.
    return chat_actions.request(actor, room, name, inputs) or unavailable
