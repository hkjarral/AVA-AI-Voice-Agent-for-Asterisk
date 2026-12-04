"""An installation already at schema 44 gains the agent_turns columns added later (question, late_card)."""
import sqlite3
from contextlib import closing

from services import accounts
from services.accounts import AccountStore


def test_a_schema_44_install_gains_the_turn_columns_on_the_next_start(chat_site):
    store, _, _, _ = chat_site
    with closing(store._connect()) as db:
        for column in ("question", "late_card", "intent_status", "intent_claim"):
            db.execute(f"ALTER TABLE agent_turns DROP COLUMN {column}")
        db.execute("PRAGMA user_version=44")
        db.commit()
        assert "question" not in {row[1] for row in db.execute("PRAGMA table_info(agent_turns)")}
    AccountStore()  # the next start migrates again
    with closing(sqlite3.connect(store.path)) as db:
        columns = {row[1] for row in db.execute("PRAGMA table_info(agent_turns)")}
        assert {"question", "late_card", "intent_status", "intent_claim"} <= columns
        assert db.execute("PRAGMA user_version").fetchone()[0] == accounts._SCHEMA_VERSION == 49
        assert db.execute("SELECT 1 FROM schema_migrations WHERE version=45").fetchone()
