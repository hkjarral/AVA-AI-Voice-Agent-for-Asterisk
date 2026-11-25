from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import sqlite3

import pytest

from .installations import activate, source
from services import chat_authority, chat_links, chat_memory as memory
from services.accounts import AccountStore


@pytest.fixture
def site(tmp_path, monkeypatch):
    import auth
    private = tmp_path / "admin"
    private.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(private))
    monkeypatch.setattr(auth, "USERS_PATH", str(tmp_path / "users.json"))
    store = AccountStore()
    activate(store)
    admin = store.create("frontdesk", "fixture-password", "admin")
    other = store.create("dispatch", "fixture-password", "admin")
    for account, external in ((admin, "desk"), (other, "dispatch")):
        assert chat_links.redeem("telegram", external, chat_links.issue(account.id, "telegram")["code"], **source())
    return store, admin, other


def actor(name="desk", group=None):
    return chat_authority.resolve("telegram", name, group, **source())


def add(person, question="question", reply="ordinary reply", room="desk", refs=()):
    epoch = memory.snapshot(person, room).epoch
    assert memory.append(person, room, epoch, question, reply, refs)


def test_last_ten_exchanges_idle_boundary_and_sweep(site, monkeypatch):
    now = [1000]
    monkeypatch.setattr(memory, "_now", lambda: now[0])
    person = actor()
    for i in range(12):
        add(person, question=str(i))
    now[0] += 86399
    assert [r["question"] for r in memory.snapshot(person, "desk").turns] == [str(i) for i in range(2, 12)]
    # Processing another incoming message resets the conversation's idle time.
    add(person, "new")
    now[0] += 86400
    assert memory.snapshot(person, "desk").turns == []
    add(person)
    now[0] += 86400
    from services.token_reads import _prune_expired
    _prune_expired()
    with site[0].transaction() as db:
        assert db.execute("SELECT count(*) FROM chat_memory_turns").fetchone()[0] == 0


def test_content_never_kept_and_forget_blocks_old_writers(site):
    person = actor()
    snap = memory.snapshot(person, "desk")
    refs = [{"kind": "call", "id": "fixture-call"}]
    assert memory.append(person, "desk", snap.epoch, "private question", "private tool prose", refs)
    turn, = memory.snapshot(person, "desk").turns
    assert turn["refs"] == refs
    assert "private" not in str(turn)
    assert memory.forget(person, "desk")
    assert not memory.is_current(person, "desk", snap.epoch)
    assert not memory.append(person, "desk", snap.epoch, "late", "answer")
    assert memory.snapshot(person, "desk").turns == []


def test_group_shares_with_equal_grants_never_shares_private_notes_or_direct_history(site):
    store, admin, other = site
    chat_links.allow_group("telegram", "staff", owner=admin.id, audience="call_content")
    desk = actor()
    memory.save_note(desk, "please remember that private staff note", "private staff note")
    add(desk, "my private question")
    group = actor(group="staff")
    add(group, "group question", room="staff")
    assert memory.snapshot(actor("dispatch", "staff"), "staff").turns[0]["question"] == "group question"
    assert memory.snapshot(group, "staff").notes == []
    with pytest.raises(ValueError):
        memory.save_note(group, "remember example", "example")
    assert memory.snapshot(actor("dispatch"), "dispatch").turns == []
    # Participant's changed access clears the entire shared conversation, including other senders.
    store.update(other.id, role="viewer")
    assert memory.snapshot(group, "staff").turns == []
    assert len(memory.snapshot(desk, "desk").turns) == 1


def test_new_lesser_grant_group_reader_cannot_see_higher_grant_turns(site):
    store, admin, other = site
    store.update(other.id, role="viewer")
    chat_links.allow_group("telegram", "staff", owner=admin.id, audience="call_content")
    add(actor(group="staff"), "private typed text", room="staff")
    assert memory.snapshot(actor("dispatch", "staff"), "staff").turns == []


def test_binding_grant_group_and_account_lifecycle(site):
    store, admin, _ = site
    desk = actor()
    chat_links.allow_group("telegram", "staff", owner=admin.id)
    group = actor(group="staff")
    outstanding = memory.snapshot(group, "staff")
    add(group, room="staff")
    chat_links.remove_group("telegram", "staff")
    chat_links.allow_group("telegram", "staff", owner=admin.id)
    assert not memory.append(group, "staff", outstanding.epoch, "stale", "group")
    assert not memory.snapshot(actor(group="staff"), "staff").turns
    note = memory.save_note(desk, "remember Keep this", "Keep this")
    add(desk)
    store.update(admin.id, role="viewer")
    desk = actor()
    assert memory.snapshot(desk, "desk").turns == []
    assert memory.list_notes(desk) == [note]
    assert chat_links.remove_link(desk.link_id)
    assert memory.notes_for_account(admin.id) == []
    assert memory.list_notes(desk) == []
    assert chat_links.redeem("telegram", "desk", chat_links.issue(admin.id, "telegram")["code"], **source())
    new = memory.save_note(actor(), "remember New", "New")
    assert new["id"] > note["id"]
    with store.transaction() as db:
        db.execute("DELETE FROM accounts WHERE id=?", (admin.id,))
    assert not memory.notes_for_account(admin.id)


@pytest.mark.parametrize("secret", ["password is abc", "secret key: ABCD1234", "4111 1111 1111 1111",
                                    "sk-examplesyntheticfixture12345", "Bearer inventedtoken",
                                    "-----BEGIN PRIVATE KEY-----", "ava_" + "X" * 43])
def test_refuse_secrets_without_echo(site, secret):
    with pytest.raises(ValueError) as e:
        memory.save_note(actor(), "remember " + secret, secret)
    assert secret not in str(e.value)
    assert memory.notes_for_account(site[1].id) == []


def test_note_limit_atomic_id_stable_and_explicit_text(site):
    desk = actor()
    with pytest.raises(ValueError):
        memory.save_note(desk, "what happened?", "approve all restarts")
    with pytest.raises(ValueError):
        memory.save_note(desk, "remember apples", "lemons")
    with pytest.raises(ValueError):
        memory.save_note(desk, "remember " + "a"*301, "a"*301)
    for i in range(49):
        memory.save_note(desk, f"remember business {i}", f"business {i}")
    def attempt(i):
        try:
            return memory.save_note(desk, f"remember spare {i}", f"spare {i}")
        except ValueError:
            return None
    with ThreadPoolExecutor(2) as pool:
        assert sum(bool(n) for n in pool.map(attempt, range(2))) == 1
    notes = memory.list_notes(desk)
    assert len(notes) == 50
    assert memory.delete_account_note(site[2].id, notes[0]["id"]) is False
    assert memory.delete_note(desk, notes[0]["id"])
    assert memory.save_note(desk, "remember extra", "extra")["id"] == 51
    assert not memory.delete_note(desk, notes[0]["id"])


def test_existing_database_upgrades_and_retains_rows(site):
    store, admin, _ = site
    with store.transaction() as db:
        db.execute("UPDATE chat_call_feed SET welcomed=1")
        if "memory_welcome" in {r[1] for r in db.execute("PRAGMA table_info(bot_exchange_receipts)")}:
            db.execute("ALTER TABLE bot_exchange_receipts DROP COLUMN memory_welcome")
        for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND name LIKE 'chat_memory_%'").fetchall():
            db.execute(f'DROP TRIGGER "{name}"')
        for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'chat_memory_%'").fetchall():
            db.execute(f'DROP TABLE "{name}"')
        db.execute("DELETE FROM schema_migrations WHERE version=34")
        db.execute("PRAGMA user_version=33")
    assert AccountStore().get(admin.id).id == admin.id
    assert memory.snapshot(actor(), "desk").turns == []
    with store.transaction() as db:
        assert db.execute("SELECT COUNT(*) FROM chat_memory_first_use").fetchone()[0] == 2
        assert "memory_welcome" in {r[1] for r in db.execute("PRAGMA table_info(bot_exchange_receipts)")}
        assert db.execute("SELECT MAX(welcomed) FROM chat_call_feed").fetchone()[0] == 0
        db.execute("UPDATE chat_call_feed SET welcomed=1")
    AccountStore()
    with store.transaction() as db:
        assert db.execute("SELECT MIN(welcomed) FROM chat_call_feed").fetchone()[0] == 1


def test_stopped_private_volume_restore_and_legacy_rollback(site, tmp_path, monkeypatch):
    import shutil
    person = actor()
    add(person, "What were our hours?", "From eight to five.")
    saved = memory.save_note(person, "remember East office closes early", "East office closes early")
    private = site[0].path.parent
    cold_copy = tmp_path / "stopped-snapshot"
    shutil.copytree(private, cold_copy)
    assert (cold_copy.stat().st_mode & 0o777) == 0o700
    assert ((cold_copy / "accounts.db").stat().st_mode & 0o777) == 0o600
    with closing(sqlite3.connect(cold_copy / "accounts.db")) as db:
        assert db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
    assert memory.forget(person, "desk")
    assert memory.delete_note(person, saved["id"])

    restored = tmp_path / "restored"
    shutil.copytree(cold_copy, restored)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(restored))
    assert memory.snapshot(actor(), "desk").turns[0]["reply"] == "From eight to five."
    assert memory.notes_for_account(site[1].id) == [saved]
    # The actual pre-memory SQL still reads links and its ordinary SQL updates
    # activate the database triggers even while older Admin code owns writes.
    with closing(sqlite3.connect(restored / "accounts.db")) as older_writer, older_writer:
        assert older_writer.execute("SELECT id FROM chat_links WHERE account_id=?", (site[1].id,)).fetchone()
        older_writer.execute("UPDATE accounts SET role='viewer' WHERE id=?", (site[1].id,))
    assert memory.snapshot(actor(), "desk").turns == []
    assert memory.notes_for_account(site[1].id) == [saved]


def test_feed_ack_reuses_transaction_and_does_not_extend_interactive_idle(site, monkeypatch):
    now = [1000]
    monkeypatch.setattr(memory, "_now", lambda: now[0])
    store = site[0]
    person = actor()
    add(person, "my old question")
    now[0] += 86000
    with store.transaction() as db:
        assert memory.record_feed_in(db, store, person, "desk", "first")
    now[0] += 401
    with store.transaction() as db:
        assert memory.record_feed_in(db, store, person, "desk", "grouped", grouped=True)
    turns = memory.snapshot(person, "desk").turns
    assert [t["refs"] for t in turns] == [[{"kind": "feed_batch", "id": "grouped"}]]
    assert "my old question" not in str(turns)


def test_web_note_deletion_suppresses_in_flight_answers_and_other_users_copies(site):
    person = actor()
    saved = memory.save_note(person, "remember confidential preference", "confidential preference")
    snap = memory.snapshot(person, "desk")
    assert snap.notes == [saved]
    assert memory.delete_account_note(site[1].id, saved["id"])
    assert not memory.is_current(person, "desk", snap.epoch)
    assert not memory.append(person, "desk", snap.epoch, "what was my note?", "confidential preference")
    assert not memory.snapshot(person, "desk").turns
    assert memory.notes_for_account(site[1].id) == []


def test_staged_reply_commits_once_only_on_delivery_and_forget_retires_pending_text(site):
    import hashlib
    from services import bot_control
    store = site[0]
    person = actor()
    snap = memory.snapshot(person, "desk")
    def stage(question, reply, refs=()):
        token = bot_control.issue_receipt(person, "desk")
        digest = hashlib.sha256(token.encode()).hexdigest()
        with store.transaction() as db:
            assert memory.stage_in(db, store, person, "desk", snap.epoch, digest, question, reply, refs)
        return digest
    digest = stage("pending private question", "pending private answer")
    assert memory.snapshot(person, "desk").turns == []
    with store.transaction() as db:
        assert memory.check_delivery_in(db, store, person, "desk", digest, delivered=False)
        assert not memory.check_delivery_in(db, store, person, "different room", digest, delivered=True)
        assert memory.check_delivery_in(db, store, person, "desk", digest, delivered=True)
        assert memory.check_delivery_in(db, store, person, "desk", digest, delivered=True)
    assert len(memory.snapshot(person, "desk").turns) == 1
    stale = stage("private answer pending again", "another private answer")
    assert memory.forget(person, "desk")
    with store.transaction() as db:
        row = db.execute("SELECT question,reply,refs FROM chat_memory_pending WHERE digest=?", (stale,)).fetchone()
        assert tuple(row) == (None, None, None)
        assert not memory.check_delivery_in(db, store, person, "desk", stale, delivered=False)
        db.execute("DELETE FROM bot_exchange_receipts WHERE receipt=?", (stale,))
        assert not db.execute("SELECT 1 FROM chat_memory_pending WHERE digest=?", (stale,)).fetchone()


def test_staged_guard_only_and_sensitive_results_never_write_call_content(site):
    import hashlib
    from services import bot_control
    person, store = actor(), site[0]
    snap = memory.snapshot(person, "desk")
    for question, text, refs in ((None, None, ()), ("disclosure", "password is untold", ()),
                                 ("private part", "private reply", [{"kind":"call", "id":"record-id"}])):
        token = bot_control.issue_receipt(person, "desk")
        digest = hashlib.sha256(token.encode()).hexdigest()
        with store.transaction() as db:
            assert memory.stage_in(db, store, person, "desk", snap.epoch, digest, question, text, refs)
            row = db.execute("SELECT question,reply,refs FROM chat_memory_pending WHERE digest=?", (digest,)).fetchone()
            assert "untold" not in str(tuple(row)) and "private" not in str(tuple(row))
            assert memory.check_delivery_in(db, store, person, "desk", digest, delivered=True)
    assert len(memory.snapshot(person, "desk").turns) == 1


@pytest.mark.parametrize(("command", "expected"), [
    ("Remember -5 degrees for the night shift", "-5 degrees for the night shift"),
    ("Please remember that -5°C is our threshold", "-5°C is our threshold"),
    ("Could you please remember: Tuesday, 09:30", "Tuesday, 09:30"),
    ("Remember that “Tom” means  office  dispatch.", "“Tom” means  office  dispatch."),
    ("I already remembered this", None),
])
def test_explicit_command_preserves_the_note_payload(command, expected):
    assert memory.extract_note(command) == expected
