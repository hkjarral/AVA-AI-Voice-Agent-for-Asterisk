"""Per-link call-feed settings owned by Core."""

from dataclasses import dataclass
from datetime import datetime
import re

from services import chat_authority, chat_links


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


@dataclass(frozen=True)
class FeedSettings:
    level: str
    started_at: float
    quiet_start: str | None
    quiet_end: str | None
    digest_at: str


def migrate(db, applied_at):
    db.execute("""CREATE TABLE IF NOT EXISTS chat_call_feed (
        link_id TEXT PRIMARY KEY,
        level TEXT NOT NULL DEFAULT 'every_call' CHECK(level IN ('every_call','missed_failed','digest_only')),
        started_at REAL NOT NULL,
        quiet_start TEXT,
        quiet_end TEXT,
        digest_at TEXT NOT NULL DEFAULT '18:00'
    )""")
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


def _settings_in(db, store, actor):
    if (
        actor.audience != "direct"
        or not actor.has("calls.read")
        or not chat_authority.current_in(db, store, actor)
    ):
        return None
    row = db.execute("""SELECT level, started_at, quiet_start, quiet_end, digest_at
        FROM chat_call_feed WHERE link_id=?""", (actor.link_id,)).fetchone()
    return FeedSettings(**dict(row)) if row else None


def settings(actor):
    store = chat_links._store()
    with store.transaction() as db:
        return _settings_in(db, store, actor)


def handle(actor, text):
    """Interpret a closed set of operator choices with no model or transcript access."""
    command = " ".join(text.casefold().split()).rstrip(" ?.!")
    if command == "/feed" or command.startswith("/feed "):
        command = command.removeprefix("/feed").strip()
    elif command not in LEVELS:
        return None
    if actor.audience != "direct":
        return "Feed settings apply to your direct chat. Open it and send /feed."
    store = chat_links._store()
    with store.transaction() as db:
        current = _settings_in(db, store, actor)
        if current is None:
            return "This link has no call-feed access. Ask your AVA administrator to check your access."
        if command in LEVELS:
            db.execute("UPDATE chat_call_feed SET level=? WHERE link_id=?", (LEVELS[command], actor.link_id))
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
        return f"Your feed level is {_LABELS[current.level]}. {HELP}"
