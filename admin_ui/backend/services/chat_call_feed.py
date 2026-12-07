"""Per-link call-feed settings owned by Core."""

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import re
import sqlite3

from services import chat_authority, chat_links, chat_report_events
from src.core.call_feed_events import scan


EVENT_KIND = "operator_feed"
DIGEST_KIND = "operator_digest"
MANAGED_KINDS = {EVENT_KIND, DIGEST_KIND}
LEVELS = {
    "every call": "every_call",
    "only missed and failed": "missed_failed",
    "only tell me about missed calls": "missed_failed",
    "digest only": "digest_only",
}
_LABELS = {
    "every_call": "every call",
    "missed_failed": "only missed and failed calls",
    "digest_only": "digest only",
}
HELP = (
    "Open this chat's feed settings with /feed. To change the level, say Every call, "
    "Only missed and failed, or Digest only. Set quiet hours with /feed quiet hours 22:00-06:00 "
    "or clear them with /feed quiet hours off. Set your digest time with /feed digest at 18:00."
)
_CLOCK = r"(?:[01][0-9]|2[0-3]):[0-5][0-9]"
# Card fields a person may choose, in card order. Called number is off by default, as before.
CARD_FIELDS = (
    "time", "caller_number", "caller_name", "called_number", "agent", "duration",
    "transfer_destination", "outcome", "summary", "tool_warning", "recording_link",
)
DEFAULT_CARD_FIELDS = tuple(field for field in CARD_FIELDS if field != "called_number")


@dataclass(frozen=True)
class FeedSettings:
    level: str
    started_at: float
    quiet_start: str | None
    quiet_end: str | None
    digest_at: str
    announce_answered: bool = True
    card_fields: tuple[str, ...] = DEFAULT_CARD_FIELDS
    separate_live_messages: bool = False


def card_fields(value):
    """Stored JSON list to the ordered tuple the card builder renders; unreadable means the defaults."""
    import json

    try:
        chosen = json.loads(value) if isinstance(value, str) else None
    except ValueError:
        chosen = None
    if not isinstance(chosen, list):
        return DEFAULT_CARD_FIELDS
    return tuple(field for field in CARD_FIELDS if field in chosen)


def migrate_live_cards(db):
    columns = {row[1] for row in db.execute("PRAGMA table_info(chat_call_feed)")}
    for column, definition in (
        ("announce_answered", "INTEGER NOT NULL DEFAULT 1"),
        ("card_fields", "TEXT"),
        ("separate_live_messages", "INTEGER NOT NULL DEFAULT 0"),
    ):
        if column not in columns:
            db.execute(f"ALTER TABLE chat_call_feed ADD COLUMN {column} {definition}")


def migrate(db, applied_at):
    db.execute("""CREATE TABLE IF NOT EXISTS chat_call_feed (
        link_id TEXT PRIMARY KEY,
        level TEXT NOT NULL DEFAULT 'every_call' CHECK(level IN ('every_call','missed_failed','digest_only')),
        started_at REAL NOT NULL,
        quiet_start TEXT,
        quiet_end TEXT,
        digest_at TEXT NOT NULL DEFAULT '18:00'
    )""")
    if "viewer_scope" not in {row[1] for row in db.execute("PRAGMA table_info(chat_call_feed)")}:
        db.execute("ALTER TABLE chat_call_feed ADD COLUMN viewer_scope TEXT")
    db.execute("""CREATE TRIGGER IF NOT EXISTS chat_call_feed_remove_link AFTER DELETE ON chat_links
        BEGIN DELETE FROM chat_call_feed WHERE link_id=OLD.id; END""")
    db.execute("""INSERT OR IGNORE INTO chat_call_feed(link_id, started_at)
        SELECT l.id, MAX(l.linked_at, ?)
        FROM chat_links l JOIN accounts a ON l.account_id=a.id
        JOIN active_chat_installations i ON i.channel=l.channel AND i.binding=l.installation_binding
        WHERE a.role='admin' AND a.disabled=0""", (datetime.fromisoformat(applied_at).timestamp(),))


def add_default(db, link_id, owner_id, now):
    db.execute("""INSERT INTO chat_call_feed(link_id, started_at)
        SELECT ?, ? FROM accounts WHERE id=? AND role='admin' AND disabled=0""",
        (link_id, now, owner_id))
    provision_delivery_slots(db, link_id)


def provision_delivery_slots(db, link_id=None):
    # A managed slot reuses the established report lease, native send and hold protocol.
    db.execute("""INSERT OR IGNORE INTO chat_subscriptions(
        handle, owner, link_id, channel, binding, weekdays, local_time, created, updated, event_spec)
        SELECT l.id, l.account_id, l.id, l.channel, l.installation_binding, '[0,1,2,3,4,5,6]',
            f.digest_at, CAST(f.started_at AS INTEGER), CAST(f.started_at AS INTEGER),
            json_object('kind', ?)
        FROM chat_call_feed f JOIN chat_links l ON l.id=f.link_id
        WHERE (? IS NULL OR l.id=?)""", (EVENT_KIND, link_id, link_id))
    rows = db.execute("""SELECT l.id, l.account_id, l.channel, l.installation_binding,
        f.digest_at, CAST(f.started_at AS INTEGER) FROM chat_call_feed f JOIN chat_links l ON l.id=f.link_id
        WHERE (? IS NULL OR l.id=?)""", (link_id, link_id))
    db.executemany("""INSERT OR IGNORE INTO chat_subscriptions(handle,owner,link_id,channel,binding,
        local_time,created,updated,weekdays,event_spec)
        VALUES(?,?,?,?,?,?,?,?,'[0,1,2,3,4,5,6]',json_object('kind',?))""", (
        (hashlib.sha256(f"ava-call-digest:{row[0]}".encode()).hexdigest()[:32],
         row[1], row[0], row[2], row[3], row[4], row[5], row[5], DIGEST_KIND)
        for row in rows
    ))
    if link_id is not None:
        return
    db.execute("""CREATE TRIGGER IF NOT EXISTS chat_call_feed_remove_digest AFTER DELETE ON chat_links
        BEGIN
            DELETE FROM chat_subscriptions WHERE link_id=OLD.id AND json_extract(event_spec,'$.kind')='operator_digest';
        END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS chat_call_feed_remove_slot AFTER DELETE ON chat_links
        BEGIN
            DELETE FROM chat_subscriptions WHERE handle=OLD.id AND json_extract(event_spec,'$.kind')='operator_feed';
        END""")


def eligible(db, store, actor, prefs, now, zone, kind):
    from services.chat_subscriptions import quiet_now

    if prefs is None or _settings_in(db, store, actor) != prefs:
        return False
    return kind == DIGEST_KIND or (
        prefs.level != "digest_only" and not quiet_now(now, zone, prefs.quiet_start, prefs.quiet_end)
    )


def _candidates(actor, prefs, cursor, zone, *, collect):
    from services.call_cards import read_classification
    from services.chat_subscriptions import quiet_now

    if not chat_report_events._history_enabled():
        return [], cursor
    passed = cursor
    matches = []
    try:
        with chat_report_events._reader(chat_report_events._history_path()) as db:
            if db is None:
                return [], cursor
            since = datetime.fromtimestamp(prefs.started_at, timezone.utc).isoformat()
            events = scan(db, after=cursor, limit=100, ended_after=since)
        for event in events:
            ended = datetime.fromisoformat(event.ended_at)
            if ended.tzinfo is None:
                ended = ended.replace(tzinfo=timezone.utc)
            if quiet_now(ended.timestamp(), zone, prefs.quiet_start, prefs.quiet_end):
                passed = event.sequence
                continue
            if prefs.level != "every_call":
                outcome = read_classification(event.record_id, actor)
                if outcome is None:
                    break
                if outcome not in {"missed", "failed"}:
                    passed = event.sequence
                    continue
            matches.append(event)
            if not collect:
                break
    except (OSError, sqlite3.Error, ValueError, OverflowError):
        pass
    return matches, passed


def due(db, row, actor, prefs, now, zone, *, claim):
    from services import chat_feed_pacing as pacing

    cap = pacing.budget(db, row, now)
    if not cap.available:
        return None
    saved = pacing.pending(db, row, actor, prefs, now, zone)
    if saved is not None:
        return saved["last_seq"]
    events, passed = _candidates(actor, prefs, row["last_occurrence"], zone, collect=cap.group)
    if not events:
        if passed > row["last_occurrence"]:
            db.execute("UPDATE chat_subscriptions SET last_occurrence=? WHERE handle=?", (passed, row["handle"]))
        return None
    if cap.group and len(events) > 1:
        if claim:
            pacing.create(db, row, actor, prefs, [(event.sequence, event.record_id) for event in events], now, zone)
        return events[-1].sequence
    if cap.individual >= pacing.RECIPIENT_CARDS:
        return None
    return events[0].sequence


def history_available():
    """An existing batch survives a temporarily missing or unreadable source."""
    if not chat_report_events._history_enabled():
        return False
    try:
        with chat_report_events._reader(chat_report_events._history_path()) as db:
            if db is None:
                return False
            scan(db, after=0, limit=1)
            return True
    except (OSError, sqlite3.Error, ValueError):
        return False


def _ledger_head():
    if chat_report_events._history_enabled():
        try:
            with chat_report_events._reader(chat_report_events._history_path()) as db:
                if db is not None:
                    return db.execute("SELECT coalesce(max(sequence), 0) FROM chat_call_feed_events").fetchone()[0]
        except (OSError, sqlite3.Error):
            pass
    return None


def _record_for_occurrence(actor, occurrence):
    from services.call_cards import read_call

    try:
        with chat_report_events._reader(chat_report_events._history_path()) as db:
            if db is None:
                return None
            candidates = scan(db, after=occurrence - 1, limit=1)
            if not candidates or candidates[0].sequence != occurrence:
                return None
            record_id = candidates[0].record_id
            # The engine's call reference lets a live call card be edited into this card.
            row = db.execute("SELECT call_id FROM call_records WHERE id=?", (record_id,)).fetchone()
        call = read_call(record_id, actor)
        if call is not None:
            return record_id, call, row[0] if row else None
    except (OSError, sqlite3.Error, ValueError):
        return None
    return None


async def read_event(actor, occurrence, zone, level, fields=None):
    from services.call_cards import build_card, classify, summarize_call

    found = await asyncio.to_thread(_record_for_occurrence, actor, occurrence)
    if found is None:
        return None
    record_id, call, call_id = found
    if level == "missed_failed" and classify(call) not in {"missed", "failed"}:
        return None
    if not await asyncio.to_thread(chat_authority.current, actor):
        return None
    chosen = DEFAULT_CARD_FIELDS if fields is None else fields
    # Fields the person turned off cost nothing: no model summary, no recording lookup.
    summary = await summarize_call(call, actor) if "summary" in chosen else None
    from services.call_feed_content import has_recording

    recording = "recording_link" in chosen and await asyncio.to_thread(has_recording, record_id, actor)
    return {
        **build_card(call, actor, zone=zone, summary=summary, fields=chosen),
        "_record_id": record_id,
        "_has_recording": recording,
        "_call_key": call_id,
    }


def _settings_in(db, store, actor):
    if (
        actor.audience != "direct"
        or not actor.has("calls.read")
        or not chat_authority.current_in(db, store, actor)
    ):
        return None
    row = db.execute("""SELECT level, started_at, quiet_start, quiet_end, digest_at,
        announce_answered, card_fields, separate_live_messages
        FROM chat_call_feed WHERE link_id=? AND (? OR viewer_scope=?)""", (
            actor.link_id, actor.on_behalf_of.is_admin, actor.access_version if actor.has("calls.content") else None,
        )).fetchone()
    if not row:
        return None
    values = dict(row)
    values["announce_answered"] = bool(values["announce_answered"])
    values["separate_live_messages"] = bool(values["separate_live_messages"])
    values["card_fields"] = card_fields(values["card_fields"])
    return FeedSettings(**values)


def _enable_for_viewer(db, actor, level):
    stamp = datetime.now(timezone.utc).timestamp()
    db.execute("""INSERT INTO chat_call_feed(link_id,level,started_at,viewer_scope) VALUES(?,?,?,?)
        ON CONFLICT(link_id) DO UPDATE SET level=excluded.level, started_at=excluded.started_at,
        viewer_scope=excluded.viewer_scope""", (actor.link_id, level, stamp, actor.access_version))
    provision_delivery_slots(db, actor.link_id)
    db.execute("""UPDATE chat_subscriptions SET created=? WHERE link_id=?
        AND json_extract(event_spec,'$.kind') IN ('operator_feed','operator_digest')""",
        (int(stamp), actor.link_id))


def settings(actor):
    store = chat_links._store()
    with store.transaction() as db:
        return _settings_in(db, store, actor)


def _change_level(db, actor, current, level):
    if current.level == "digest_only" and level != "digest_only":
        head = _ledger_head()
        if head is None:
            return False
        db.execute("UPDATE chat_subscriptions SET last_occurrence=max(last_occurrence,?) WHERE handle=?",
                   (head, actor.link_id))
    db.execute("UPDATE chat_call_feed SET level=? WHERE link_id=?", (level, actor.link_id))
    return True


class Unavailable(Exception):
    pass


def public(prefs):
    return {"level": prefs.level, "digest_at": prefs.digest_at, "announce_answered": prefs.announce_answered,
            "card_fields": list(prefs.card_fields), "separate_live_messages": prefs.separate_live_messages}


def set_level(actor, level=None, *, announce_answered=None, card_fields=None, separate_live_messages=None):
    """The browser's call-card settings: the same rules as the chat's /feed level commands."""
    import json

    if level is not None and level not in _LABELS:
        raise ValueError("invalid level")
    if card_fields is not None and (
        not isinstance(card_fields, (list, tuple)) or set(card_fields) - set(CARD_FIELDS)
    ):
        raise ValueError("invalid card fields")
    store = chat_links._store()
    with store.transaction() as db:
        current = _settings_in(db, store, actor)
        if current is None:
            # A viewer opts in with a level first; options alone never start a feed.
            if level is None or not actor.has("calls.content") or not chat_authority.current_in(db, store, actor):
                raise Unavailable()
            _enable_for_viewer(db, actor, level)
        elif level is not None and level != current.level and not _change_level(db, actor, current, level):
            raise Unavailable()
        for column, value in (
            ("announce_answered", None if announce_answered is None else int(bool(announce_answered))),
            ("separate_live_messages", None if separate_live_messages is None else int(bool(separate_live_messages))),
            ("card_fields", None if card_fields is None else json.dumps([f for f in CARD_FIELDS if f in card_fields])),
        ):
            if value is not None:
                db.execute(f"UPDATE chat_call_feed SET {column}=? WHERE link_id=?", (value, actor.link_id))
        return public(_settings_in(db, store, actor))



def fixed_command(text):
    """Bare feed commands documented for Slack, using the handler's clock syntax."""
    command = " ".join(text.casefold().split()).rstrip(" ?.!")
    if command in LEVELS or command in {"feed", "feed quiet hours off", "feed quiet hours", "feed uncertain"}:
        return True
    return bool(re.fullmatch(rf"feed quiet hours {_CLOCK}-{_CLOCK}|feed digest at {_CLOCK}|"
                             r"feed uncertain [0-9a-f]{32}", command))


def handle(actor, text):
    """Interpret a closed set of operator choices with no model or transcript access."""
    command = " ".join(text.casefold().split()).rstrip(" ?.!")
    if command == "/feed" or command.startswith("/feed "):
        command = command.removeprefix("/feed").strip()
    elif command == "feed uncertain" or command.startswith("feed uncertain "):
        command = command.removeprefix("feed ")
    elif command not in LEVELS:
        return None
    if actor.audience != "direct":
        return "Feed settings apply to your direct chat. Open it and send /feed."
    store = chat_links._store()
    with store.transaction() as db:
        current = _settings_in(db, store, actor)
        if current is None:
            if not actor.has("calls.content") or not chat_authority.current_in(db, store, actor):
                return "This link has no call-feed access. Ask your AVA administrator to grant call content access."
            if command not in LEVELS:
                return f"Choose what to receive in this chat before the feed starts. {HELP}"
            level = LEVELS[command]
            _enable_for_viewer(db, actor, level)
            return f"Your feed is set to {_LABELS[level]}. Send /feed to change it again."
        if command == "uncertain" or command.startswith("uncertain "):
            from services import chat_feed_pacing
            from services.chat_subscriptions import _now

            return chat_feed_pacing.uncertain_page(db, actor, int(_now()), command.removeprefix("uncertain").strip())
        if command in LEVELS:
            if not _change_level(db, actor, current, LEVELS[command]):
                return ("Your feed is still digest only because AVA could not read Call History. "
                        "Check Call History in AVA and choose your feed level again.")
            return f"Your feed is set to {_LABELS[LEVELS[command]]}. Send /feed to change it again."
        if command == "quiet hours off":
            db.execute("UPDATE chat_call_feed SET quiet_start=NULL, quiet_end=NULL WHERE link_id=?", (actor.link_id,))
            return "Quiet hours are off. Send /feed to change them again."
        if quiet := re.fullmatch(rf"quiet hours ({_CLOCK})-({_CLOCK})", command):
            start, end = quiet.groups()
            if start == end:
                return "Choose different start and end times. For example, send /feed quiet hours 22:00-06:00."
            db.execute("UPDATE chat_call_feed SET quiet_start=?, quiet_end=? WHERE link_id=?", (start, end, actor.link_id))
            return f"Quiet hours are {start} to {end} in AVA's time zone. Send /feed to change them again."
        if digest := re.fullmatch(rf"digest at ({_CLOCK})", command):
            time = digest.group(1)
            db.execute("UPDATE chat_call_feed SET digest_at=? WHERE link_id=?", (time, actor.link_id))
            return f"Your digest time is {time} in AVA's time zone. Send /feed to change it again."
        return f"Your feed level is {_LABELS[current.level]}. {HELP} Send /feed uncertain to review updates whose delivery could not be confirmed."


_ROW_HEADINGS = {"handled": "Handled", "missed": "Missed", "failed": "Failed", "unknown": "Unconfirmed"}


def _row_fields(record_id, actor, fields):
    """A list row follows the person's card fields. Caller identity stays off list rows, as before."""
    from services.call_cards import classify, read_call

    if not {"agent", "outcome"} & set(fields):
        return []
    call = read_call(record_id, actor, include_content=False)
    if call is None:
        return []
    parts = [call["agent"]] if "agent" in fields else []
    if "outcome" in fields:
        parts.append(_ROW_HEADINGS.get(classify(call), "Unconfirmed"))
    return parts


def list_batch(actor, handle, *, shown=None):
    """Render one bounded page. Bind fresh per-call references, never send raw database keys."""
    from services import call_feed_actions, chat_feed_pacing as pacing
    from services.chat_subscriptions import _now
    from zoneinfo import ZoneInfo
    from services.chat_subscriptions import _zone

    unavailable = {"kind": "text", "text": "This call list is unavailable. Open your own direct chat and send /feed."}
    if not isinstance(handle, str) or not re.fullmatch("[0-9a-f]{32}", handle):
        return unavailable
    store = chat_links._store()
    with store.transaction() as db:
        prefs = _settings_in(db, store, actor)
        if prefs is None:
            return unavailable
        now = int(_now())
        page = db.execute(
            """SELECT b.batch,p.offset FROM chat_feed_pages p JOIN chat_feed_batches b ON b.batch=p.batch
            WHERE p.handle=? AND b.link_id=? AND b.scope=? AND b.visible=1 AND b.expires>?""",
            (handle, actor.link_id, pacing.scope(actor), now),
        ).fetchone()
        if page is None:
            return unavailable
        members = db.execute(
            """SELECT position,seq,record_id FROM chat_feed_batch_items WHERE batch=? AND position>=?
            ORDER BY position LIMIT ?""",
            (page["batch"], page["offset"], pacing.PAGE_SIZE),
        ).fetchall()
        hint = call_feed_actions.command_hint(actor)
        lines = ["Calls in this feed update:"]
        try:
            with chat_report_events._reader(chat_report_events._history_path()) as history:
                if history is None or not chat_report_events._history_enabled():
                    return {
                        "kind": "text",
                        "text": "Call History is unavailable. Check the connection in AVA, then open this list again.",
                    }
                history.execute("BEGIN")
                for item in members:
                    observed = scan(history, after=item["seq"] - 1, limit=1)
                    entry = observed[0] if observed else None
                    if entry is None or (entry.sequence, entry.record_id) != (item["seq"], item["record_id"]):
                        lines.append(f"{item['position']+1}. Removed from Call History.")
                        continue
                    timestamp = datetime.fromisoformat(entry.ended_at)
                    if timestamp.tzinfo is None:
                        timestamp = timestamp.replace(tzinfo=timezone.utc)
                    stamp = timestamp.astimezone(ZoneInfo(_zone())).strftime("%b %d %H:%M %Z")
                    token = call_feed_actions.bind_reference(db, actor, entry.record_id, now)
                    if token is None:
                        return unavailable
                    parts = [stamp] if "time" in prefs.card_fields else []
                    parts += _row_fields(entry.record_id, actor, prefs.card_fields)
                    lines.append(f"{item['position']+1}. {' · '.join([*parts, f'{hint} open {token}'])}")
                    if shown is not None:
                        shown.append(entry.record_id)
        except (OSError, ValueError, sqlite3.Error):
            return {
                "kind": "text",
                "text": "Call History is unavailable. Check the connection in AVA, then open this list again.",
            }
        nxt = db.execute(
            "SELECT handle FROM chat_feed_pages WHERE batch=? AND offset=?",
            (page["batch"], page["offset"] + pacing.PAGE_SIZE),
        ).fetchone()
        if nxt:
            lines.append(f"Next page: {hint} list {nxt[0]}")
        return {"kind": "text", "text": "\n".join(lines)}
