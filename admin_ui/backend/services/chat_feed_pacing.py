"""Durable per-recipient membership and send budgets for the operator call feed."""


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
    if "feed_batch" not in {row[1] for row in db.execute("PRAGMA table_info(chat_subscriptions)")} :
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
