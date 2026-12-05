"""Named operator accounts. The recovery login stays in the legacy credentials file."""
from __future__ import annotations

import json
import os
import re
import sqlite3
from services.sqlite_files import ensure_private_database
import uuid
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from services.account_audit import enqueue, identity
from services.admin_state import state_path


CAPABILITIES = ("calls.read", "calls.content", "config.read", "config.approve", "outbound.call")
ROLE_CAPABILITIES = {
    "admin": frozenset(CAPABILITIES) - {"outbound.call"},
    "viewer": frozenset({"calls.read", "config.read"}),
}


@dataclass(frozen=True)
class Account:
    id: str
    username: str
    role: str
    extra_capabilities: frozenset[str]
    disabled: bool
    token_version: int
    is_recovery: bool = False
    session_generation: str = ""
    edit_version: str = ""

    @property
    def capabilities(self) -> frozenset[str]:
        return ROLE_CAPABILITIES[self.role] | self.extra_capabilities


@dataclass(frozen=True)
class AccountAction:
    actor_id: str
    request_id: str | None
    expected_version: str | None


class StaleAccountEdit(ValueError):
    def __init__(self, current: Account):
        self.current = current


def _claim_action(db, row, operation, action):
    """Atomically consume the intent or identify a replay before checking its stale version."""
    if action is None:
        return True
    identity = (row["id"], action.actor_id, operation)
    key = (*identity, action.request_id)
    if action.request_id and db.execute("""SELECT 1 FROM account_mutation_receipts
            WHERE account_id=? AND actor_id=? AND operation=? AND request_id=?""", key).fetchone():
        return False
    if action.expected_version is not None and action.expected_version != row["edit_version"]:
        raise StaleAccountEdit(_account(row))
    if action.request_id:
        db.execute("""INSERT INTO account_mutation_receipts(account_id,actor_id,operation,request_id,versioned)
                      VALUES(?,?,?,?,?)""", (*key, action.expected_version is not None))
        if action.expected_version:
            # A compacted versioned receipt still cannot authorize a later save
            # from the original form. Unversioned receipts have no such fence.
            db.execute("""DELETE FROM account_mutation_receipts WHERE rowid IN (
                SELECT rowid FROM account_mutation_receipts WHERE account_id=? AND actor_id=?
                AND operation=? AND versioned=1 ORDER BY rowid DESC LIMIT -1 OFFSET 64)""", identity)
    return True


RESERVED_NAMES = frozenset({'admin', 'recovery', 'system', 'assistant', 'gateway', 'external', 'migration'})


def validate_username(name):
    if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9._-]{2,63}', name):
        raise ValueError('Invalid username')
    if name.casefold() in RESERVED_NAMES:
        raise ValueError('reserved')
    return name


def validate_password(password):
    if not isinstance(password, str) or not 10 <= len(password) <= 1024:
        raise ValueError('Use a password between 10 and 1024 characters')


def _legacy():
    import auth
    return auth.read_login_directory()[0]


def _legacy_login_enabled(entry):
    return isinstance(entry, dict) and bool(entry.get("hashed_password")) and not entry.get("disabled")


def recovery_account(username: str | None = None) -> Account:
    users = _legacy()
    name = username if username is not None else ("admin" if "admin" in users else next(iter(users), "admin"))
    return Account("recovery", name, "admin", frozenset(), not _legacy_login_enabled(users.get(name)), 0, True)


def _grants(role, extras):
    grants = frozenset(extras)
    if role not in ROLE_CAPABILITIES or not grants.issubset(CAPABILITIES):
        raise ValueError("Unknown role or capability")
    return grants


def _account(row):
    if row is None:
        return None
    return Account(row["id"], row["username"], row["role"], frozenset(json.loads(row["extra_capabilities"])),
                   bool(row["disabled"]), row["token_version"], session_generation=row["session_generation"],
                   edit_version=row["edit_version"])


def account_db_path() -> Path:
    import auth
    return state_path("accounts.db", legacy=Path(auth.USERS_PATH).with_name("accounts.db"))


_SCHEMA_VERSION = 51


class AccountStore:
    def __init__(self, db_path: str | Path | None = None):
        self.path = Path(db_path) if db_path else account_db_path()
        if db_path or os.environ.get("AAVA_ADMIN_STATE_DIR") is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        ensure_private_database(self.path)
        with closing(self._connect()) as db:
            if db.execute("PRAGMA user_version").fetchone()[0] >= _SCHEMA_VERSION:
                return
        with self.transaction() as db:
            previous_version = db.execute("PRAGMA user_version").fetchone()[0]
            if previous_version >= _SCHEMA_VERSION:
                return
            db.execute("CREATE TABLE IF NOT EXISTS schema_migrations(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
            db.execute("""CREATE TABLE IF NOT EXISTS accounts(
                id TEXT PRIMARY KEY, username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                username_key TEXT NOT NULL UNIQUE, password_hash TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('viewer','admin')), extra_capabilities TEXT NOT NULL,
                disabled INTEGER NOT NULL DEFAULT 0, token_version INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""")
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(1,?)", (self._now(),))
            db.execute("""CREATE TABLE IF NOT EXISTS account_audit(
                seq INTEGER PRIMARY KEY, event_id TEXT NOT NULL UNIQUE, ts TEXT NOT NULL, actor TEXT,
                target TEXT NOT NULL, summary TEXT NOT NULL, changes TEXT NOT NULL)""")
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(2,?)", (self._now(),))
            db.execute("""CREATE TABLE IF NOT EXISTS api_tokens(
                id TEXT PRIMARY KEY, name TEXT NOT NULL, token_hash TEXT NOT NULL UNIQUE, scopes TEXT NOT NULL,
                created_by TEXT NOT NULL, created_at TEXT NOT NULL, expires_at TEXT,
                last_used_at TEXT, revoked_at TEXT, issuance_id TEXT, UNIQUE(created_by,issuance_id))""")
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(3,?)", (self._now(),))
            db.execute("""CREATE TABLE IF NOT EXISTS account_password_reset_requests(
                account_id TEXT NOT NULL, actor TEXT NOT NULL, request_id TEXT NOT NULL,
                PRIMARY KEY(account_id,actor,request_id))""")
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(4,?)", (self._now(),))
            if "session_generation" not in {row[1] for row in db.execute("PRAGMA table_info(accounts)")}:
                db.execute("ALTER TABLE accounts ADD COLUMN session_generation TEXT NOT NULL DEFAULT ''")
            db.execute("CREATE TABLE IF NOT EXISTS account_import_receipts(id TEXT PRIMARY KEY)")
            db.execute("""CREATE TABLE IF NOT EXISTS account_import_token_bindings(
                id TEXT PRIMARY KEY, token_hash TEXT NOT NULL UNIQUE, created_by TEXT NOT NULL,
                scopes TEXT NOT NULL, expires_at TEXT, revoked_at TEXT)""")
            db.execute("""CREATE TABLE IF NOT EXISTS account_import_issuance(
                created_by TEXT NOT NULL, issuance_id TEXT NOT NULL, PRIMARY KEY(created_by,issuance_id))""")
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(5,?)", (self._now(),))
            if "edit_version" not in {row[1] for row in db.execute("PRAGMA table_info(accounts)")}:
                db.execute("ALTER TABLE accounts ADD COLUMN edit_version TEXT NOT NULL DEFAULT ''")
                db.execute("UPDATE accounts SET edit_version=lower(hex(randomblob(16)))")
            db.execute("""CREATE TRIGGER IF NOT EXISTS account_insert_version AFTER INSERT ON accounts BEGIN
                UPDATE accounts SET edit_version=lower(hex(randomblob(16))) WHERE id=NEW.id; END""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS account_update_version AFTER UPDATE OF
                role,extra_capabilities,disabled,password_hash,session_generation ON accounts BEGIN
                UPDATE accounts SET edit_version=lower(hex(randomblob(16))) WHERE id=NEW.id; END""")
            db.execute("""CREATE TABLE IF NOT EXISTS account_mutation_receipts(
                account_id TEXT NOT NULL,actor_id TEXT NOT NULL,operation TEXT NOT NULL,request_id TEXT NOT NULL,
                versioned INTEGER NOT NULL,PRIMARY KEY(account_id,actor_id,operation,request_id))""")
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(6,?)", (self._now(),))
            for table in ('api_tokens','account_import_token_bindings'):
                if 'recovery_creator' not in {row[1] for row in db.execute(f'PRAGMA table_info({table})')}:
                    db.execute(f'ALTER TABLE {table} ADD COLUMN recovery_creator TEXT')
                    names = list(_legacy())
                    # Old tokens recorded only the shared recovery ID. A unique
                    # legacy login can be bound; an ambiguous issuer stays suspended.
                    db.execute(f"UPDATE {table} SET recovery_creator=? WHERE created_by='recovery'",(names[0] if len(names)==1 else '',))
            db.execute("CREATE TABLE IF NOT EXISTS recovery_session_baselines(username TEXT PRIMARY KEY,fingerprint TEXT NOT NULL)")
            if 'actor_principal_id' not in {row[1] for row in db.execute('PRAGMA table_info(account_audit)')}:
                db.execute('ALTER TABLE account_audit ADD COLUMN actor_principal_id TEXT')
            db.execute('INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(7,?)',(self._now(),))
            db.execute("""CREATE TABLE IF NOT EXISTS mcp_access(id INTEGER PRIMARY KEY CHECK(id=1),
                        enabled INTEGER NOT NULL CHECK(enabled IN (0,1)))""")
            db.execute('INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(8,?)',(self._now(),))
            from services.token_reads import create_read_tables
            create_read_tables(db)
            db.execute('INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(9,?)',(self._now(),))
            db.execute("""CREATE TABLE IF NOT EXISTS call_ava_settings(
                id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL DEFAULT 1,
                pin TEXT, allowlist TEXT NOT NULL DEFAULT '[]', engine TEXT NOT NULL DEFAULT 'null',
                extension TEXT, version INTEGER NOT NULL DEFAULT 1)""")
            db.execute("INSERT OR IGNORE INTO call_ava_settings(id) VALUES(1)")
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(10,?)", (self._now(),))
            db.execute("CREATE TABLE IF NOT EXISTS call_ava_failures(caller TEXT NOT NULL,at REAL NOT NULL)")
            db.execute("""CREATE TABLE IF NOT EXISTS call_ava_lockouts(
                id TEXT PRIMARY KEY, caller TEXT, started REAL NOT NULL, expires REAL, cleared REAL,
                reported INTEGER NOT NULL DEFAULT 0)""")
            db.execute("""CREATE TABLE IF NOT EXISTS call_ava_grants(
                call_id TEXT PRIMARY KEY, caller TEXT NOT NULL, digest BLOB NOT NULL, expires REAL NOT NULL,
                version INTEGER NOT NULL)""")
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(11,?)", (self._now(),))
            db.execute("""CREATE TABLE IF NOT EXISTS call_ava_tool_audit(
                id INTEGER PRIMARY KEY, call_id TEXT NOT NULL, caller TEXT NOT NULL, tool TEXT NOT NULL,
                at REAL NOT NULL, outcome TEXT NOT NULL)""")
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(12,?)", (self._now(),))
            db.execute("""CREATE TABLE IF NOT EXISTS chat_links(id TEXT PRIMARY KEY,account_id TEXT NOT NULL,
                channel TEXT NOT NULL,external_id TEXT NOT NULL,linked_at REAL NOT NULL,last_used_at REAL,
                UNIQUE(channel,external_id))""")
            db.execute("""CREATE TABLE IF NOT EXISTS chat_link_codes(digest BLOB PRIMARY KEY,account_id TEXT NOT NULL,
                auth_version INTEGER NOT NULL,channel TEXT NOT NULL,expires REAL NOT NULL,consumed INTEGER NOT NULL DEFAULT 0)""")
            db.execute("CREATE INDEX IF NOT EXISTS chat_codes_by_owner ON chat_link_codes(account_id)")
            db.execute("""CREATE TABLE IF NOT EXISTS chat_groups(channel TEXT NOT NULL,group_id TEXT NOT NULL,
                audience TEXT NOT NULL,added_by TEXT NOT NULL,PRIMARY KEY(channel,group_id))""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS chat_delete_account AFTER DELETE ON accounts BEGIN
                DELETE FROM chat_links WHERE account_id=OLD.id;
                DELETE FROM chat_link_codes WHERE account_id=OLD.id;
                END""")
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(13,?)", (self._now(),))
            db.execute("CREATE TABLE IF NOT EXISTS chat_request_usage(account_id TEXT NOT NULL,channel TEXT NOT NULL,at REAL NOT NULL)")
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(14,?)", (self._now(),))
            db.execute("""CREATE TABLE IF NOT EXISTS assistant_actions(
                id INTEGER PRIMARY KEY AUTOINCREMENT,at TEXT NOT NULL,account_id TEXT,channel TEXT NOT NULL,
                kind TEXT NOT NULL,result TEXT NOT NULL,message_text TEXT,revision INTEGER,call_id TEXT)""")
            db.execute("""CREATE TABLE IF NOT EXISTS assistant_activity_settings(
                id INTEGER PRIMARY KEY CHECK(id=1),capture_text INTEGER NOT NULL CHECK(capture_text IN (0,1)))""")
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(15,?)", (self._now(),))
            db.execute("""CREATE TABLE IF NOT EXISTS bot_install(
                id INTEGER PRIMARY KEY CHECK(id=1), install_id TEXT NOT NULL, generation INTEGER NOT NULL DEFAULT 0,
                enabled INTEGER NOT NULL DEFAULT 0, telegram_token TEXT, telegram_username TEXT, license_key TEXT, first_connected_at INTEGER,
                api_version INTEGER, last_seen_at INTEGER, health TEXT)""")
            db.execute("INSERT OR IGNORE INTO bot_install(id,install_id) VALUES(1,lower(hex(randomblob(16))))")
            db.execute("""CREATE TABLE IF NOT EXISTS bot_exchange_receipts(
                receipt TEXT PRIMARY KEY, account_id TEXT NOT NULL, link_id TEXT NOT NULL, channel TEXT NOT NULL,
                conversation TEXT NOT NULL, expires_at INTEGER NOT NULL, setup_test INTEGER NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS bot_exchange_counts(
                account_id TEXT PRIMARY KEY, delivered INTEGER NOT NULL, tests_delivered INTEGER NOT NULL)""")
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(16,?)", (self._now(),))
            if not db.execute("SELECT 1 FROM schema_migrations WHERE version=17").fetchone():
                db.execute("""CREATE TABLE IF NOT EXISTS chat_installations(channel TEXT PRIMARY KEY,
                    identity TEXT NOT NULL, binding TEXT NOT NULL UNIQUE, generation INTEGER NOT NULL,
                    epoch INTEGER NOT NULL)""")
                db.execute("""CREATE VIEW IF NOT EXISTS active_chat_installations AS
                    SELECT i.* FROM chat_installations i JOIN bot_install b ON b.id=1
                    WHERE b.enabled=1 AND b.generation=i.generation""")
                # Ledger replays may encounter current tables. Keep grants with a known installation.
                for table in ("chat_link_codes", "chat_links", "chat_groups", "bot_exchange_receipts"):
                    columns = {r["name"] for r in db.execute(f"PRAGMA table_info({table})")}
                    if "installation_binding" not in columns:
                        db.execute(f"ALTER TABLE {table} ADD COLUMN installation_binding TEXT NOT NULL DEFAULT ''")
                    db.execute(f"""DELETE FROM {table} WHERE NOT EXISTS (
                        SELECT 1 FROM chat_installations i
                        WHERE i.channel={table}.channel AND i.binding={table}.installation_binding)""")
                receipt_columns = {r["name"] for r in db.execute("PRAGMA table_info(bot_exchange_receipts)")}
                for field, definition in (("generation", "INTEGER NOT NULL DEFAULT 0"),
                                          ("admitted", "INTEGER NOT NULL DEFAULT 0"),
                                          ("audience", "TEXT NOT NULL DEFAULT ''"),
                                          ("account_version", "INTEGER NOT NULL DEFAULT 0")):
                    if field not in receipt_columns:
                        db.execute(f"ALTER TABLE bot_exchange_receipts ADD COLUMN {field} {definition}")
                count_schema = db.execute("PRAGMA table_info(bot_exchange_counts)").fetchall()
                if [r["name"] for r in count_schema if r["pk"]] != ["account_id", "installation_binding"]:
                    db.execute("ALTER TABLE bot_exchange_counts RENAME TO unscoped_bot_exchange_counts")
                    db.execute("""CREATE TABLE bot_exchange_counts(
                        account_id TEXT NOT NULL, installation_binding TEXT NOT NULL,
                        delivered INTEGER NOT NULL, tests_delivered INTEGER NOT NULL,
                        PRIMARY KEY(account_id,installation_binding))""")
                    if "installation_binding" in {r["name"] for r in count_schema}:
                        db.execute("""INSERT INTO bot_exchange_counts SELECT c.account_id,c.installation_binding,
                            c.delivered,c.tests_delivered FROM unscoped_bot_exchange_counts c
                            JOIN chat_installations i ON i.binding=c.installation_binding""")
                    db.execute("DROP TABLE unscoped_bot_exchange_counts")
                db.execute("""UPDATE bot_install SET health=NULL,telegram_username=NULL
                    WHERE NOT EXISTS (SELECT 1 FROM active_chat_installations WHERE channel='telegram')""")
                db.execute("INSERT INTO schema_migrations(version,applied_at) VALUES(17,?)", (self._now(),))
            db.execute("""CREATE TABLE IF NOT EXISTS chat_channel_settings(
                channel TEXT PRIMARY KEY CHECK(channel IN ('slack','whatsapp')),
                enabled INTEGER NOT NULL DEFAULT 0, generation INTEGER NOT NULL DEFAULT 0,
                settings TEXT NOT NULL DEFAULT '{}', health TEXT, last_seen_at INTEGER,
                proactive INTEGER NOT NULL DEFAULT 0, template_verified INTEGER NOT NULL DEFAULT 0)""")
            db.executemany("INSERT OR IGNORE INTO chat_channel_settings(channel) VALUES(?)", [
                ("slack",), ("whatsapp",),
            ])
            db.execute("DROP VIEW IF EXISTS active_chat_installations")
            db.execute("""CREATE VIEW active_chat_installations AS
                SELECT i.* FROM chat_installations i JOIN bot_install b ON i.channel='telegram' AND b.id=1
                WHERE b.enabled=1 AND b.generation=i.generation
                UNION ALL
                SELECT i.* FROM chat_installations i JOIN chat_channel_settings c ON i.channel=c.channel
                WHERE c.enabled=1 AND c.generation=i.generation""")
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(18,?)", (self._now(),))
            db.execute("""CREATE TABLE IF NOT EXISTS bot_clock(
                id INTEGER PRIMARY KEY CHECK(id=1), latest INTEGER NOT NULL)""")
            db.execute("""INSERT OR IGNORE INTO bot_clock(id,latest)
                SELECT 1,MAX(COALESCE(first_connected_at,0),COALESCE(last_seen_at,0),
                    COALESCE((SELECT MAX(last_seen_at) FROM chat_channel_settings),0))
                FROM bot_install WHERE id=1""")
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(19,?)", (self._now(),))
            db.execute("""CREATE TABLE IF NOT EXISTS chat_unlinked_counts(
                channel TEXT PRIMARY KEY CHECK(channel IN ('telegram','whatsapp','slack')),
                binding TEXT NOT NULL, day TEXT NOT NULL, requests INTEGER NOT NULL)""")
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(20,?)", (self._now(),))
            db.execute("""CREATE TABLE IF NOT EXISTS chat_subscriptions(
                handle TEXT PRIMARY KEY, owner TEXT NOT NULL, link_id TEXT NOT NULL,
                channel TEXT NOT NULL, binding TEXT NOT NULL, group_id TEXT,
                weekdays TEXT NOT NULL, local_time TEXT NOT NULL, created INTEGER NOT NULL,
                paused INTEGER NOT NULL DEFAULT 0, manual INTEGER,
                last_occurrence INTEGER NOT NULL DEFAULT 0, occurrence INTEGER,
                state TEXT NOT NULL DEFAULT 'scheduled', reason TEXT, receipt TEXT UNIQUE,
                lease_end INTEGER, updated INTEGER NOT NULL, version INTEGER NOT NULL DEFAULT 1)""")
            db.execute("CREATE INDEX IF NOT EXISTS chat_subscription_channel ON chat_subscriptions(channel,binding)")
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(21,?)", (self._now(),))
            cols = {column["name"] for column in db.execute("PRAGMA table_info(chat_subscriptions)")}
            for column, declaration in (("delivery_mode","TEXT"),("notice_accepted","INTEGER NOT NULL DEFAULT 0"),
                                        ("receipt_generation","INTEGER")):
                if column not in cols:
                    db.execute(f"ALTER TABLE chat_subscriptions ADD COLUMN {column} {declaration}")
            if "last_customer_at" not in {column["name"] for column in db.execute("PRAGMA table_info(chat_links)")}:
                db.execute("ALTER TABLE chat_links ADD COLUMN last_customer_at INTEGER")
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(22,?)", (self._now(),))
            from services.chat_approval import create_tables as create_chat_decisions
            create_chat_decisions(db)
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(23,?)", (self._now(),))
            subscription_columns = {r["name"] for r in db.execute("PRAGMA table_info(chat_subscriptions)")}
            for field, definition in (("event_spec", "TEXT NOT NULL DEFAULT '{}'"), ("window_start", "INTEGER")):
                if field not in subscription_columns:
                    db.execute(f"ALTER TABLE chat_subscriptions ADD COLUMN {field} {definition}")
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(24,?)", (self._now(),))
            from services import chat_approval, chat_approval_settings
            chat_approval_settings.create_tables(db)
            chat_approval.upgrade_tables(db)
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(25,?)", (self._now(),))
            chat_approval.install_grant_revocation(db)
            if "limit_reached" not in {r[1] for r in db.execute("PRAGMA table_info(chat_home_outbox)")}:
                db.execute("ALTER TABLE chat_home_outbox ADD COLUMN limit_reached INTEGER NOT NULL DEFAULT 0")
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(26,?)", (self._now(),))
            from services import chat_call_feed

            applied_at = self._now()
            chat_call_feed.migrate(db, applied_at)
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(27,?)", (applied_at,))
            chat_call_feed.provision_delivery_slots(db)
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(28,?)", (self._now(),))
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(29,?)", (self._now(),))
            from services import chat_feed_pacing
            chat_feed_pacing.migrate(db)
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(30,?)", (self._now(),))
            from services import call_feed_actions

            call_feed_actions.migrate(db)
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(31,?)", (self._now(),))
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(32,?)", (self._now(),))
            chat_feed_pacing.migrate_delivery_notices(db)
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(33,?)", (self._now(),))
            from services import chat_memory
            chat_memory.migrate(db)
            if not db.execute("SELECT 1 FROM schema_migrations WHERE version=34").fetchone():
                db.execute("UPDATE chat_call_feed SET welcomed=0")
                db.execute("INSERT OR IGNORE INTO chat_memory_first_use SELECT id FROM chat_links")
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(34,?)", (self._now(),))
            chat_memory.migrate_feed_turns(db)
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(35,?)", (self._now(),))
            from services import chat_actions
            chat_actions.create_tables(db)
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(36,?)", (self._now(),))
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(37,?)", (self._now(),))
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(38,?)", (self._now(),))
            from services import chat_operator_notices
            chat_operator_notices.migrate(db)
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(39,?)", (self._now(),))
            from services import ui_preferences
            ui_preferences.migrate(db)
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(40,?)", (self._now(),))
            from services import pipeline_edits
            pipeline_edits.migrate(db)
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(41,?)", (self._now(),))
            # Delivered replies per installation and UTC day, beside the lifetime counts.
            db.execute("""CREATE TABLE IF NOT EXISTS bot_exchange_daily(installation_binding TEXT NOT NULL,
                day TEXT NOT NULL, delivered INTEGER NOT NULL, PRIMARY KEY(installation_binding,day))""")
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(42,?)", (self._now(),))
            # Live call cards: per-link answered switch, card fields and WhatsApp separate messages.
            chat_call_feed.migrate_live_cards(db)
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(43,?)", (self._now(),))
            # Core-owned turns, investigations, audit and outboxes for the optional assistant container.
            from services import agent_store
            agent_store.migrate(db)
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(44,?)", (self._now(),))
            # 45: agent_turns keeps the question and a late card; the room-retire trigger clears both.
            # The block above is idempotent, so bumping the version re-runs it on existing installs.
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(45,?)", (self._now(),))
            # 46: journaled optional-package publication and operation-owned admission drain.
            from services import optional_migrations
            optional_migrations.migrate(db)
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(46,?)", (self._now(),))
            from services import bot_removal
            bot_removal.migrate(db)
            from services import agent_card_recovery
            agent_card_recovery.migrate(db, legacy=previous_version == 47)
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(47,?)", (self._now(),))
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(48,?)", (self._now(),))
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(49,?)", (self._now(),))
            # 50: existing schema-49 installs need the additive intent/privacy columns,
            # proposal cursor and authoritative action-outcome triggers above.
            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(50,?)", (self._now(),))
            # 51: typed edits. Old complete job JSON remains claimable, but
            # its old card must be reviewed again under the new card contract.
            if previous_version < 51:
                old_cards=db.execute("SELECT * FROM chat_action_intents WHERE name='call.place' AND version=1 AND state='draft'").fetchall()
                from services.chat_call_flow import _retire
                for old_card in old_cards:
                    _retire(db,old_card)
                    db.execute("UPDATE chat_action_intents SET result=?,notice='due' WHERE id=?",("Calling was updated. Request a fresh call review before approving.",old_card["id"]))
                    db.execute("DELETE FROM chat_call_reviews WHERE intent_id=?",(old_card["id"],))

            db.execute("INSERT OR IGNORE INTO schema_migrations(version,applied_at) VALUES(51,?)", (self._now(),))
            db.execute(f"PRAGMA user_version={_SCHEMA_VERSION}")

    def accept_legacy_version(self, username, fingerprint):
        # Bind claim-free 7.x sessions to the password in use at the first 8.0
        # startup. Once the password changes, that compatibility window closes.
        with closing(self._connect()) as reader:
            old = reader.execute('SELECT fingerprint FROM recovery_session_baselines WHERE username=?',(username,)).fetchone()
            if old and old[0] in ('',fingerprint):
                return old[0] == fingerprint
        with self.transaction() as db:
            db.execute('INSERT OR IGNORE INTO recovery_session_baselines VALUES (?,?)',(username,fingerprint))
            db.execute("UPDATE recovery_session_baselines SET fingerprint='' WHERE username=? AND fingerprint!=? AND fingerprint!=''",(username,fingerprint))
            return db.execute('SELECT fingerprint FROM recovery_session_baselines WHERE username=?',(username,)).fetchone()[0] == fingerprint

    @staticmethod
    def _now():
        return datetime.now(timezone.utc).isoformat()

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        return db

    @contextmanager
    def transaction(self):
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            yield db

    def create(self, username, password, role, extra_capabilities=(), *, actor=None):
        import auth
        validate_username(username)
        validate_password(password)
        grants = _grants(role, extra_capabilities)
        user_key = username.casefold()
        digest = auth.get_password_hash(password)
        account_id = uuid.uuid4().hex
        stamp = self._now()
        with self.transaction() as db:
            if any(name.casefold() == user_key for name in auth.load_users()):
                raise ValueError("reserved")
            try:
                db.execute("""INSERT INTO accounts
                    (id,username,username_key,password_hash,role,extra_capabilities,created_at,updated_at)
                    VALUES (?,?,?,?,?,?,?,?)""",
                    (account_id, username, user_key, digest, role, json.dumps(sorted(grants)), stamp, stamp))
            except sqlite3.IntegrityError:
                raise ValueError("Username is already in use") from None
            enqueue(db, actor=actor, target="user:"+account_id, summary="User created",
                    changes=[{"path":"role","before":{"missing":True},"after":role},
                             {"path":"extra_capabilities","before":{"missing":True},"after":sorted(grants)}])
            return _account(self._named(db, account_id))

    @staticmethod
    def _named(db, account_id):
        return db.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone()

    def get(self, account_id):
        if account_id == "recovery":
            return recovery_account()
        with closing(self._connect()) as db:
            return _account(self._named(db, account_id))

    def get_by_username(self, username):
        with closing(self._connect()) as db:
            return _account(db.execute("SELECT * FROM accounts WHERE username_key=?", (username.casefold(),)).fetchone())

    def list(self):
        with closing(self._connect()) as db:
            return [recovery_account(), *(_account(row) for row in db.execute("SELECT * FROM accounts ORDER BY username_key"))]

    def credential_snapshot(self, *, account_id=None, username=None):
        """Account and password hash from one read for internal session validation."""
        with closing(self._connect()) as db:
            row = (self._named(db, account_id) if account_id is not None else
                   db.execute("SELECT * FROM accounts WHERE username_key=?", (username.casefold(),)).fetchone())
        return (_account(row), row["password_hash"]) if row is not None else None

    def verify(self, username, password):
        import auth
        with closing(self._connect()) as db:
            row = db.execute("SELECT * FROM accounts WHERE username_key=?", (username.casefold(),)).fetchone()
        usable = row and not row["disabled"] and all(name.casefold() != username.casefold() for name in _legacy())
        digest = row["password_hash"] if usable else auth._dummy_password_hash
        if auth.verify_password(password, digest) and usable:
            return _account(row)
        return None

    def _editable(self, db, account_id):
        if account_id == "recovery":
            raise ValueError("The recovery account is managed on the host")
        row = self._named(db, account_id)
        if row is None:
            raise KeyError(account_id)
        return row

    @staticmethod
    def _guard_last_admin(db, row):
        if row["role"] != "admin" or row["disabled"]:
            return
        legacy = _legacy()
        if any(_legacy_login_enabled(entry) for entry in legacy.values()):
            return
        # A name reserved by users.json cannot authenticate through a named
        # account, even while that particular host login is disabled.
        reserved = {name.casefold() for name in legacy}
        remaining = db.execute("SELECT username_key FROM accounts WHERE role='admin' AND disabled=0 AND id!=?",
                               (row["id"],))
        if not any(candidate["username_key"] not in reserved for candidate in remaining):
            raise ValueError("Keep at least one enabled administrator")

    def update(self, account_id, *, role=None, extra_capabilities=None, actor=None, action=None):
        with self.transaction() as db:
            row = self._editable(db, account_id)
            if not _claim_action(db, row, "access", action):
                return _account(row)
            desired_role = row["role"] if role is None else role
            grants = _grants(desired_role, json.loads(row["extra_capabilities"]) if extra_capabilities is None else extra_capabilities)
            changes = []
            for path, old, new in (("role", row["role"], desired_role),
                                   ("extra_capabilities", json.loads(row["extra_capabilities"]), sorted(grants))):
                if old != new:
                    changes.append({"path":path,"before":old,"after":new})
            if not changes:
                return _account(row)
            if desired_role != "admin":
                self._guard_last_admin(db, row)
            db.execute("UPDATE accounts SET role=?,extra_capabilities=?,updated_at=? WHERE id=?",
                       (desired_role, json.dumps(sorted(grants)), self._now(), account_id))
            enqueue(db, actor=actor, target="user:"+account_id, summary="User access changed", changes=changes)
            return _account(self._named(db, account_id))

    def set_password(self, account_id, password, *, expected_hash=None, actor=None, request_id=None, action=None):
        import auth
        validate_password(password)
        digest = auth.get_password_hash(password)
        with self.transaction() as db:
            row = self._editable(db, account_id)
            if not _claim_action(db, row, "password", action):
                return _account(row)
            if expected_hash is not None and row["password_hash"] != expected_hash:
                raise ValueError("Password changed during this request")
            if request_id is not None:
                name, principal_id = identity(actor)
                if principal_id and db.execute('SELECT 1 FROM account_password_reset_requests WHERE account_id=? AND actor=? AND request_id=?',
                                               (account_id,name,str(request_id))).fetchone():
                    # A pre-identity receipt used the actor's display name.
                    return _account(row)
                receipt = db.execute(
                    "INSERT OR IGNORE INTO account_password_reset_requests(account_id,actor,request_id) VALUES(?,?,?)",
                    (account_id, principal_id or name, str(request_id)),
                )
                if receipt.rowcount == 0:
                    return _account(row)
            enqueue(db, actor=actor, target="user:"+account_id, summary="User password changed",
                    changes=[{"path":"password","before":{"secret":True},"after":{"secret":True}}])
            db.execute("UPDATE accounts SET password_hash=?,token_version=token_version+1,updated_at=? WHERE id=?",
                       (digest, self._now(), account_id))
            return _account(self._named(db, account_id))

    def set_disabled(self, account_id, disabled, *, actor=None, action=None):
        if type(disabled) is not bool:
            raise ValueError("Expected a disabled flag")
        with self.transaction() as db:
            row = self._editable(db, account_id)
            if not _claim_action(db, row, "disabled", action):
                return _account(row)
            if bool(row["disabled"]) != disabled:
                if disabled:
                    self._guard_last_admin(db, row)
                enqueue(db, actor=actor, target="user:"+account_id, summary="User disabled" if disabled else "User enabled",
                        changes=[{"path":"disabled","before":bool(row["disabled"]),"after":disabled}])
                db.execute("UPDATE accounts SET disabled=?,token_version=token_version+1,updated_at=? WHERE id=?",
                           (disabled, self._now(), account_id))
            return _account(self._named(db, account_id))

    def delete(self, account_id, *, actor=None):
        with self.transaction() as db:
            self._guard_last_admin(db, self._editable(db, account_id))
            db.execute("DELETE FROM accounts WHERE id=?", (account_id,))
            enqueue(db, actor=actor, target="user:"+account_id, summary="User deleted",
                    changes=[{"path":"exists","before":True,"after":False}])
