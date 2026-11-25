"""Transactional send budgets and opaque, recipient-scoped membership of overflow cards."""

from dataclasses import dataclass
import json
from uuid import uuid4

from services.call_cards import CARD_EXPLANATION

RECIPIENT_WINDOW = 300
RECIPIENT_CARDS = 3
RECIPIENT_TOTAL = 4
CHANNEL_WINDOW = 60
CHANNEL_TOTAL = 12
PAGE_SIZE = 8
LIST_LIFETIME = 7 * 86400


def migrate(db):
    db.execute("""CREATE TABLE IF NOT EXISTS chat_feed_attempts (
        link_id TEXT NOT NULL, channel TEXT NOT NULL, binding TEXT NOT NULL, at INTEGER NOT NULL,
        individual INTEGER NOT NULL)""")
    db.execute("CREATE INDEX IF NOT EXISTS chat_feed_attempt_expiry ON chat_feed_attempts(at)")
    db.execute("CREATE INDEX IF NOT EXISTS chat_feed_attempt_recipient ON chat_feed_attempts(link_id, at)")
    db.execute("CREATE INDEX IF NOT EXISTS chat_feed_attempt_channel ON chat_feed_attempts(channel, binding, at)")
    db.execute("""CREATE TABLE IF NOT EXISTS chat_feed_batches(
        batch TEXT PRIMARY KEY, link_id TEXT NOT NULL, base_cursor INTEGER NOT NULL,
        last_seq INTEGER NOT NULL, selection TEXT NOT NULL, scope TEXT NOT NULL, grouped INTEGER NOT NULL,
        receipt TEXT, uncertain INTEGER NOT NULL DEFAULT 0, visible INTEGER NOT NULL DEFAULT 0,
        created INTEGER NOT NULL, expires INTEGER NOT NULL)""")
    if "feed_batch" not in {row[1] for row in db.execute("PRAGMA table_info(chat_subscriptions)")}:
        db.execute("ALTER TABLE chat_subscriptions ADD COLUMN feed_batch TEXT")
    db.execute("CREATE INDEX IF NOT EXISTS chat_feed_batches_receipt ON chat_feed_batches(receipt)")
    db.execute("CREATE INDEX IF NOT EXISTS chat_feed_batches_slot ON chat_feed_batches(link_id,base_cursor)")
    db.execute("CREATE INDEX IF NOT EXISTS chat_feed_batches_expiry ON chat_feed_batches(expires)")
    db.execute("""CREATE TABLE IF NOT EXISTS chat_feed_batch_items(
        batch TEXT NOT NULL, position INTEGER NOT NULL, seq INTEGER NOT NULL, record_id TEXT NOT NULL,
        PRIMARY KEY(batch,position))""")
    db.execute("""CREATE TABLE IF NOT EXISTS chat_feed_pages(
        handle TEXT PRIMARY KEY, batch TEXT NOT NULL, offset INTEGER NOT NULL, UNIQUE(batch,offset))""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS chat_feed_batch_delete AFTER DELETE ON chat_feed_batches BEGIN
        DELETE FROM chat_feed_batch_items WHERE batch=OLD.batch;
        DELETE FROM chat_feed_pages WHERE batch=OLD.batch;
    END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS chat_feed_link_delete AFTER DELETE ON chat_links BEGIN
        DELETE FROM chat_feed_batches WHERE link_id=OLD.id;
    END""")


def migrate_delivery_notices(db):
    for table, column, definition in (
        ("chat_call_feed", "welcomed", "INTEGER NOT NULL DEFAULT 0"),
        ("chat_call_feed", "last_turn_at", "INTEGER"),
        ("bot_exchange_receipts", "feed_welcome", "INTEGER NOT NULL DEFAULT 0"),
        ("chat_feed_batches", "notice_receipt", "TEXT"),
    ):
        if column not in {row[1] for row in db.execute(f"PRAGMA table_info({table})")}:
            db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
    db.execute("CREATE INDEX IF NOT EXISTS chat_feed_notice_receipt ON chat_feed_batches(notice_receipt)")


def delivery_guidance(db, row, actor, prefs, now, receipt, card, text):
    """Attach recovery guidance to the next authorized native payload, including a digest."""
    feed = "feed" if actor.channel == "slack" else "/feed"
    if card is not None and not db.execute(
        "SELECT welcomed FROM chat_call_feed WHERE link_id=?", (row["link_id"],)
    ).fetchone()[0]:
        from services.chat_conversation import MEMORY_NOTICE

        level = "each new call" if prefs.level == "every_call" else "missed and failed calls"
        card["fields"].append(["Welcome to your call feed",
                               f"This chat gets updates for {level}. {CARD_EXPLANATION} Send {feed} to choose a feed level or set quiet hours. {MEMORY_NOTICE}"])
    # An ambiguous or held notice remains owed. Reserve only the rows this
    # receipt describes so its acknowledgement cannot clear a later failure.
    owed = db.execute("""UPDATE chat_feed_batches SET notice_receipt=?
        WHERE link_id=? AND scope=? AND uncertain=1 AND visible=1 AND expires>?
          AND (notice_receipt IS NULL OR (notice_receipt!='sent' AND NOT EXISTS (
               SELECT 1 FROM chat_subscriptions s WHERE s.receipt=chat_feed_batches.notice_receipt
                 AND s.state='attempted')))""", (receipt, actor.link_id, scope(actor), now)).rowcount
    if owed:
        instruction = f"AVA could not confirm delivery of some earlier call updates. Send {feed} uncertain to see those calls."
        if card is not None:
            card["fields"].append(["Earlier updates", instruction])
        else:
            text = f"{text}\n{instruction}"
    return text


@dataclass(frozen=True)
class Budget:
    individual: int
    recipient: int
    channel: int

    @property
    def available(self):
        return self.recipient < RECIPIENT_TOTAL and self.channel < CHANNEL_TOTAL

    @property
    def group(self):
        return self.individual >= RECIPIENT_CARDS or self.channel >= CHANNEL_TOTAL - 1


def budget(db, row, now):
    recent = db.execute(
        """SELECT coalesce(sum(individual),0),count(*) FROM chat_feed_attempts
        WHERE link_id=? AND at>?""",
        (row["link_id"], now - RECIPIENT_WINDOW),
    ).fetchone()
    shared = db.execute(
        """SELECT count(*) FROM chat_feed_attempts WHERE channel=? AND binding=? AND at>?""",
        (row["channel"], row["binding"], now - CHANNEL_WINDOW),
    ).fetchone()[0]
    return Budget(*recent, shared)


def reserve(db, row, now, *, individual):
    cap = budget(db, row, now)
    if not cap.available or (individual and cap.individual >= RECIPIENT_CARDS):
        return False
    db.execute("DELETE FROM chat_feed_attempts WHERE at<=?", (now - RECIPIENT_WINDOW,))
    db.execute("DELETE FROM chat_feed_batches WHERE expires<=?", (now,))
    db.execute(
        "INSERT INTO chat_feed_attempts VALUES(?,?,?,?,?)",
        (row["link_id"], row["channel"], row["binding"], now, int(individual)),
    )
    db.execute("UPDATE chat_call_feed SET last_turn_at=? WHERE link_id=?", (now, row["link_id"]))
    return True


def _selection(prefs, zone):
    return json.dumps([prefs.level, prefs.quiet_start, prefs.quiet_end, zone])


def scope(actor):
    return f"{actor.installation_binding}:{actor.account_version}:{actor.access_version}"


def pending(db, row, actor, prefs, now, zone):
    return db.execute(
        """SELECT * FROM chat_feed_batches WHERE link_id=? AND base_cursor=?
        AND grouped=1 AND selection=? AND scope=? AND expires>? ORDER BY created DESC LIMIT 1""",
        (
            row["link_id"],
            row["last_occurrence"],
            _selection(prefs, zone),
            scope(actor),
            now,
        ),
    ).fetchone()


def create(db, row, actor, prefs, members, now, zone, *, grouped=True):
    handle = uuid4().hex
    db.execute(
        """INSERT INTO chat_feed_batches(batch,link_id,base_cursor,last_seq,selection,scope,grouped,created,expires)
        VALUES(?,?,?,?,?,?,?,?,?)""",
        (
            handle,
            row["link_id"],
            row["last_occurrence"],
            members[-1][0],
            _selection(prefs, zone),
            scope(actor),
            int(grouped),
            now,
            now + LIST_LIFETIME,
        ),
    )
    db.executemany(
        "INSERT INTO chat_feed_batch_items VALUES(?,?,?,?)",
        [(handle, index, sequence, record_id) for index, (sequence, record_id) in enumerate(members)],
    )
    db.executemany(
        "INSERT INTO chat_feed_pages VALUES(?,?,?)",
        [(handle if offset == 0 else uuid4().hex, handle, offset) for offset in range(0, len(members), PAGE_SIZE)],
    )
    return handle


def card(db, batch, actor):
    from services.call_feed_actions import button

    key = batch["batch"]
    count = db.execute("SELECT count(*) FROM chat_feed_batch_items WHERE batch=?", (key,)).fetchone()[0]
    feed = "feed" if actor.channel == "slack" else "/feed"
    return {
        "kind": "feed_overflow",
        "fields": [
            ["Calls", f"{count} more calls in your feed."],
            ["Feed settings", f"Send {feed} to change your notifications."],
        ],
        "buttons": [button("feed_list", "List calls", key)],
    }


def uncertain_page(db, actor, now, cursor):
    """Offer scoped recovery after an ambiguous native attempt without resending it."""
    filters = "link_id=? AND scope=? AND uncertain=1 AND visible=1 AND expires>?"
    params = (actor.link_id, scope(actor), now)
    before = ""
    if cursor:
        row = db.execute(
            f"SELECT created,batch FROM chat_feed_batches WHERE {filters} AND batch=?",
            (*params, cursor),
        ).fetchone()
        if row is None:
            return "This page is unavailable. Send /feed uncertain for current updates."
        before = " AND (created,batch)<(?,?)"
        params += tuple(row)
    rows = db.execute(
        f"SELECT batch FROM chat_feed_batches WHERE {filters}{before} ORDER BY created DESC,batch DESC LIMIT ?",
        (*params, PAGE_SIZE + 1),
    ).fetchall()
    if not rows:
        return "No unconfirmed call updates in the past seven days."
    from services.call_feed_actions import command_hint

    call = command_hint(actor)
    feed = "feed" if actor.channel == "slack" else "/feed"
    lines = ["Delivery could not be confirmed for these updates:"]
    for row in rows[:PAGE_SIZE]:
        lines.append(f"{call} list {row['batch']}")
    if len(rows) > PAGE_SIZE:
        lines.append(f"More: {feed} uncertain {rows[PAGE_SIZE-1]['batch']}")
    return "\n".join(lines)
