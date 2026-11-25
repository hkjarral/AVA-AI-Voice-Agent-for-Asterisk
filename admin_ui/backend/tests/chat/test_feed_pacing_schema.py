from services.accounts import AccountStore

from .test_call_feed_settings import link, site


def test_pacing_schema_upgrades_existing_account_db_without_changing_links(site):
    store, admin, _ = site
    actor = link(admin, "telegram", "3101")
    with store.transaction() as db:
        db.execute("DROP TABLE chat_feed_batches")
        db.execute("DELETE FROM schema_migrations WHERE version>=30")
        db.execute("PRAGMA user_version=29")
    reopened = AccountStore()
    assert reopened.get(admin.id).id == admin.id
    with reopened.transaction() as db:
        assert db.execute("SELECT 1 FROM schema_migrations WHERE version=30").fetchone()
        assert db.execute("SELECT count(*) FROM chat_feed_batches").fetchone()[0] == 0
        assert db.execute("SELECT 1 FROM chat_links WHERE id=?", (actor.link_id,)).fetchone()
