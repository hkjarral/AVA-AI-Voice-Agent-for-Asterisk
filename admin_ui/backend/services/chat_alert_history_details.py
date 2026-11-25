"""Re-read details from the exact ordinary History record for a direct-chat alert."""

import hashlib
import json
import re
import sqlite3

from assistant.redaction import redact_for
from services import call_cards, call_feed_actions as feed, chat_authority, chat_links
from services import chat_operator_notices as notices
from services.chat_report_events import _history_enabled, _history_path, _reader
from src.core.call_history import ordinary_call_predicate

TYPES = {"callback_requested", "unanswered_transfer"}
UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def record_reference(observation, phase):
    value = observation.history_record
    if (
        phase == "opened"
        and observation.driver in {"callback_note", "history_transfer"}
        and isinstance(value, str)
        and UUID.fullmatch(value)
    ):
        return value
    return None


def _episode(source_id, seq, now):
    try:
        with notices._source_reader() as source:
            if source is None or notices._source(source)[0] != source_id:
                return None
            row = source.execute(
                """SELECT t.record_ref,t.alert_id,t.phase,a.kind,a.subject,
                m.value AS private_key FROM chat_alert_transitions t JOIN alerts a ON t.alert_id=a.id
                JOIN chat_alert_meta m ON m.name='private_key' WHERE t.seq=? AND t.phase='opened'
                AND t.record_ref IS NOT NULL AND t.at BETWEEN ? AND ?
                AND a.state IN ('open','acknowledged')""",
                (seq, now - notices.RETENTION, now),
            ).fetchone()
            if (
                row
                and row["kind"] in TYPES
                and isinstance(row["record_ref"], str)
                and UUID.fullmatch(row["record_ref"])
            ):
                return dict(row)
    except (sqlite3.Error, OSError, ValueError):
        pass
    return None


def offer(db, actor, proof, now, text):
    if (
        proof["phase"] != "opened"
        or not notices.recipient(actor)
        or not actor.has("calls.content")
    ):
        return None
    row = _episode(proof["source_id"], proof["seq"], now)
    if (
        not row
        or row["kind"] != proof["alert_kind"]
        or notices._anchor(row) != proof["anchor"]
    ):
        return None
    parent = f"{proof['source_id']}:{proof['seq']}:{row['alert_id']}"
    token = feed.bind_reference(
        db, actor, row["record_ref"], now, purpose="alert_history", parent=parent
    )
    if token:
        return {
            "kind": "operator_alert",
            "fields": [[notices.LABELS[row["kind"]], text]],
            "buttons": [feed.button("call_alert_details", "Caller details", token)],
        }
    return None


def _current(db, actor, ref, now):
    if (
        not ref
        or ref.purpose != "alert_history"
        or not notices.recipient(actor)
        or not actor.has("calls.content")
        or not chat_authority.current_in(db, chat_links._store(), actor)
        or not _history_enabled()
    ):
        return None
    match = re.fullmatch(
        r"([0-9a-f]{64}):([1-9][0-9]{0,17}):([0-9a-f]{32})", ref.parent or ""
    )
    if not match:
        return None
    row = _episode(match[1], int(match[2]), now)
    if (
        not row
        or row["alert_id"] != match[3]
        or row["record_ref"] != ref.record_id
        or not notices.enabled(db, row["kind"])
    ):
        return None
    pref = db.execute(
        "SELECT muted FROM chat_operator_notice_cursor WHERE link_id=? AND kind=?",
        (actor.link_id, row["kind"]),
    ).fetchone()
    return row if pref and not pref[0] else None


def _render(row, actor):
    """Use the normal caller projection. Raw telephony IDs and transcripts never enter the reply."""
    from services.chat_alert_sources import transfer_observations, reference

    try:
        with _reader(_history_path()) as history:
            if history is None:
                return None
            history.execute("BEGIN")
            current = history.execute(
                f"""SELECT call_id, CASE WHEN length(CAST(diagnostics_snapshot AS BLOB)) <= 65536 THEN diagnostics_snapshot END AS snapshot
                FROM call_records WHERE id=? AND end_time IS NOT NULL AND {ordinary_call_predicate(history)}""",
                (row["record_ref"],),
            ).fetchone()
            if not current:
                return None
            columns = {c[1] for c in history.execute("PRAGMA table_info(call_records)")}
            private = call_cards._bounded_private(
                history, columns, row["record_ref"], max_bytes=call_cards.CONTENT_BYTES
            )
            if private is None:
                return None
            lines = [
                "Caller: "
                + (call_cards.caller_label(private, actor) or "Identity unavailable.")
            ]
            if row["kind"] == "unanswered_transfer":
                transfer = (
                    json.loads(current["snapshot"] or "{}").get("stage_events") or {}
                ).get("transfer")
                evidence = transfer_observations(
                    transfer, current["call_id"], row["private_key"], 0.0
                )
                if not any(
                    item.evidence.subject == row["subject"]
                    and item.evidence.outcome == "unanswered"
                    for item in evidence
                ):
                    return None
                lines.append(
                    "Asterisk or the engine recorded this transfer attempt as unanswered."
                )
            else:
                notes = history.execute(
                    """SELECT id,CASE WHEN length(CAST(text AS BLOB))<=2048 THEN text END AS text,
                    callback_number FROM call_notes WHERE record_id=? AND kind='call_back' AND origin='agent'
                    AND follow_up=1 AND done=0 LIMIT 101""",
                    (row["record_ref"],),
                ).fetchall()
                if len(notes) > 100:
                    return None
                note = next(
                    (
                        n
                        for n in notes
                        if reference(row["private_key"], "callback", n["id"])
                        == row["subject"]
                    ),
                    None,
                )
                if not note:
                    return None
                number = call_cards._safe_field(
                    actor, note["callback_number"], private, r"\+[1-9][0-9]{1,14}"
                )
                if number:
                    lines.append("Requested callback number: " + number)
                value = note["text"]
                if isinstance(value, str):
                    value = redact_for(actor, value, source={**private, "text": value})
                    if isinstance(value, str) and value.strip():
                        lines.append(
                            "Current callback note: " + " ".join(value.split())[:600]
                        )
        return "\n".join(lines)
    except (
        sqlite3.Error,
        OSError,
        ValueError,
        TypeError,
        AttributeError,
        RecursionError,
    ):
        return None


def _digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def details(actor, ref, command, args, now):
    from contextlib import closing

    if command not in {"share", "details"} or args is not None:
        return feed._text(feed.HELP)
    store = chat_links._store()
    with closing(store._connect()) as db:
        row = _current(db, actor, ref, now)
        if not row:
            return feed._text(feed.UNAVAILABLE)
        if not feed._disclosed(actor):
            message = f"{feed.CHANNEL[actor.channel]} can store the caller details and callback note shared here. Open Call History to read them privately, or choose Share in this chat."
            return feed.Reply(
                feed._card(
                    "feed_disclosure",
                    [["Sharing caller details", message]],
                    [feed.button("call_share", "Share in this chat", ref.token)],
                ),
                "notice",
            )
        text = _render(row, actor)
    if text is None:
        return feed._text(feed.UNAVAILABLE)
    return feed.Reply(
        {"kind": "text", "text": text}, f"alert_history:{ref.token}:{_digest(text)}"
    )


def check_delivery(db, actor, mode, now):
    match = re.fullmatch(r"alert_history:([0-9a-f]{32}):([0-9a-f]{64})", mode)
    if not match:
        return False
    ref = feed._lookup(db, actor, match[1], now)
    row = _current(db, actor, ref, now)
    text = _render(row, actor) if row else None
    return text is not None and _digest(text) == match[2]
