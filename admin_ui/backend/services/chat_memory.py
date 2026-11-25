"""Bounded, revocable operator conversation context in Core's private account database."""
from dataclasses import dataclass
import json
import re
import secrets
import time

from services import chat_authority, chat_links
from services.credential_spans import credential_spans

_now = time.time
IDLE_SECONDS = 86400
NOTE_LIMIT = 50
TURN_LIMIT = 10
FEED_LIMIT = 10
_REF_KINDS = {"call", "feed_call", "feed_batch", "alert", "action", "proposal"}
_REMEMBER = re.compile(
    r"(?is)^(?:(?:can|could|would)\s+you\s+)?(?:please\s+)?/?remember(?=[\s:]|$)"
    r"(?:\s+that(?=[\s:]|$))?(?::\s*|\s+|$)"
)
_SECRET_NAME = re.compile(r"(?i)\b(?:password|passphrase|passcode|secret(?:\s+key)?|api[ _-]?key|access[ _-]?token|private[ _-]?key|pin)\s*(?:[:=]|\bis\b)\s*\S")
_SECRET_TOKEN = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:ava|avs|avl)_[\w-]{16,}|\b\d{6,12}:[A-Za-z0-9_-]{20,}")
_CARD_DIGITS = re.compile(r"(?<!\d)\d(?:[ -]?\d){12,18}(?![ -]?\d)")
_BARE_CREDENTIAL = re.compile(
    r"\b(?:pin\s+(?:number\s+)?\d{3,12}\b|pw(?:\s*[:=]\s*|\s+)\S+|"
    r"(?:login|user(?:name)?)\s*[:=]?\s+[\w.@+-]+\s*/\s*\S+)", re.I | re.ASCII,
)
_SSN = re.compile(r"\b(?:SSN|social security(?: number)?)\s*(?:[:=#]|\bis\b)?\s*(?:\d{9}|\d{3}-\d{2}-\d{4})\b", re.I | re.ASCII)
_IBAN = re.compile(
    r"\b[A-Z]{2}\d{2}(?:[A-Z0-9]{11,30}|(?: [A-Z0-9]{4}){2,7} [A-Z0-9]{1,4})\b",
    re.I | re.ASCII,
)
_HIDDEN_NOTE = "This older note contains sensitive information. Delete it and save a revised note."
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


@dataclass
class MemorySnapshot:
    epoch: str
    turns: list[dict]
    notes: list[dict]


def migrate(db):
    db.execute("CREATE TABLE IF NOT EXISTS chat_memory_first_use(link_id TEXT PRIMARY KEY)")
    db.execute("""CREATE TRIGGER IF NOT EXISTS chat_memory_remove_notice AFTER DELETE ON chat_links BEGIN
        DELETE FROM chat_memory_first_use WHERE link_id=OLD.id; END""")
    if "memory_welcome" not in {r[1] for r in db.execute("PRAGMA table_info(bot_exchange_receipts)")}:
        db.execute("ALTER TABLE bot_exchange_receipts ADD COLUMN memory_welcome INTEGER NOT NULL DEFAULT 0")
    db.execute("""CREATE TABLE IF NOT EXISTS chat_memory_rooms(
        epoch TEXT PRIMARY KEY, channel TEXT NOT NULL, binding TEXT NOT NULL, room TEXT NOT NULL,
        direct_owner TEXT NOT NULL, group_id TEXT NOT NULL, capability_scope TEXT NOT NULL, last_inbound REAL NOT NULL,
        UNIQUE(channel,binding,room,direct_owner,group_id,capability_scope))""")
    db.execute("CREATE INDEX IF NOT EXISTS chat_memory_idle ON chat_memory_rooms(last_inbound)")
    db.execute("""CREATE TABLE IF NOT EXISTS chat_memory_participants(
        owner TEXT NOT NULL, epoch TEXT NOT NULL, PRIMARY KEY(owner,epoch))""")
    db.execute("""CREATE TABLE IF NOT EXISTS chat_memory_turns(
        id INTEGER PRIMARY KEY, epoch TEXT NOT NULL, question TEXT NOT NULL, reply TEXT NOT NULL, refs TEXT NOT NULL)""")
    db.execute("CREATE INDEX IF NOT EXISTS chat_memory_order ON chat_memory_turns(epoch,id)")
    db.execute("""CREATE TABLE IF NOT EXISTS chat_memory_notes(
        owner TEXT NOT NULL, id INTEGER NOT NULL, text TEXT NOT NULL, PRIMARY KEY(owner,id), UNIQUE(owner,text))""")
    db.execute("""CREATE TABLE IF NOT EXISTS chat_memory_note_sequence(
        owner TEXT PRIMARY KEY, last_id INTEGER NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS chat_memory_pending(
        digest TEXT PRIMARY KEY, epoch TEXT NOT NULL, question TEXT, reply TEXT, refs TEXT)""")
    db.execute("CREATE INDEX IF NOT EXISTS chat_memory_pending_room ON chat_memory_pending(epoch)")
    db.execute("""CREATE TRIGGER IF NOT EXISTS chat_memory_receipt_done AFTER DELETE ON bot_exchange_receipts
        BEGIN DELETE FROM chat_memory_pending WHERE digest=OLD.receipt; END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS chat_memory_retire AFTER DELETE ON chat_memory_rooms BEGIN
        UPDATE chat_memory_pending SET question=NULL,reply=NULL,refs=NULL WHERE epoch=OLD.epoch;
        DELETE FROM chat_memory_participants WHERE epoch=OLD.epoch;
        DELETE FROM chat_memory_turns WHERE epoch=OLD.epoch; END""")
    # Version 34 removed an account's notes on every unlink. Replace the
    # trigger atomically so notes last as long as at least one link remains.
    db.execute("DROP TRIGGER IF EXISTS chat_memory_unlink")
    # Invalidate the whole group's threads and scopes if any participant loses or
    # gains access, including turns authored by a different linked account.
    for event, table, owner, extra in (
        ("relink", "INSERT ON chat_links", "NEW.account_id", ""),
        ("unlink", "DELETE ON chat_links", "OLD.account_id", """DELETE FROM chat_memory_notes WHERE owner=OLD.account_id
         AND NOT EXISTS (SELECT 1 FROM chat_links WHERE account_id=OLD.account_id);"""),
        ("account_delete", "DELETE ON accounts", "OLD.id",
         "DELETE FROM chat_memory_notes WHERE owner=OLD.id; DELETE FROM chat_memory_note_sequence WHERE owner=OLD.id;"),
        ("access", """UPDATE OF role,extra_capabilities,disabled,password_hash,session_generation ON accounts
          WHEN OLD.role != NEW.role OR OLD.extra_capabilities != NEW.extra_capabilities OR OLD.disabled != NEW.disabled
          OR OLD.password_hash != NEW.password_hash OR OLD.session_generation != NEW.session_generation""", "OLD.id", ""),
    ):
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS chat_memory_{event} AFTER {table} BEGIN
            DELETE FROM chat_memory_rooms WHERE direct_owner={owner} OR (channel,binding,group_id) IN
                (SELECT r.channel,r.binding,r.group_id FROM chat_memory_rooms r
                 JOIN chat_memory_participants p ON p.epoch=r.epoch WHERE p.owner={owner} AND r.group_id!='');
            {extra} END""")
    for event, command in (("group_remove", "DELETE ON chat_groups"),
                           ("group_change", """UPDATE OF audience,installation_binding ON chat_groups
                            WHEN OLD.audience!=NEW.audience OR OLD.installation_binding!=NEW.installation_binding""")):
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS chat_memory_{event} AFTER {command} BEGIN
            DELETE FROM chat_memory_rooms WHERE channel=OLD.channel AND binding=OLD.installation_binding
            AND group_id=OLD.group_id; END""")


def migrate_feed_turns(db):
    if "from_feed" not in {r[1] for r in db.execute("PRAGMA table_info(chat_memory_turns)")}:
        db.execute("ALTER TABLE chat_memory_turns ADD COLUMN from_feed INTEGER NOT NULL DEFAULT 0")
        # v34 did not distinguish an unsolicited card from a single user-opened
        # card receipt. Both carried only a neutral reply and one scoped reference.
        db.execute("""UPDATE chat_memory_turns SET from_feed=1
            WHERE question='' AND reply='Showed referenced items.'
              AND json_array_length(refs)=1
              AND json_extract(refs,'$[0].kind') IN ('feed_call','feed_batch')""")
        # An old in-flight reply may already contain note text rejected by v35.
        # Issued receipts are limited to 4,096; dropping these asks for a fresh projection.
        db.execute("DELETE FROM bot_exchange_receipts WHERE receipt IN (SELECT digest FROM chat_memory_pending)")
    db.execute("CREATE INDEX IF NOT EXISTS chat_memory_origin_order ON chat_memory_turns(epoch,from_feed,id)")


def sweep(db, now):
    db.execute("DELETE FROM bot_exchange_receipts WHERE expires_at<=?", (now,))
    db.execute("DELETE FROM chat_memory_rooms WHERE last_inbound<=?", (now - IDLE_SECONDS,))


def _scope(principal, room):
    # A shared counts-only reader must never see another group member's
    # content-bearing typed turn. Equal effective audiences share context.
    owner = principal.on_behalf_of.id if principal.group_id is None else ""
    caps = json.dumps(sorted(principal.capabilities)) if principal.group_id is not None else ""
    return (principal.channel, principal.installation_binding, room, owner, principal.group_id or "", caps)


def _room(db, principal, room, now, *, create, inbound=False):
    scope = _scope(principal, room)
    row = db.execute("""SELECT epoch,last_inbound FROM chat_memory_rooms WHERE channel=? AND binding=?
        AND room=? AND direct_owner=? AND group_id=? AND capability_scope=?""", scope).fetchone()
    if row and row["last_inbound"] <= now - IDLE_SECONDS:
        db.execute("DELETE FROM chat_memory_rooms WHERE epoch=?", (row["epoch"],))
        row = None
    if row:
        epoch = row["epoch"]
        if inbound:
            db.execute("UPDATE chat_memory_rooms SET last_inbound=? WHERE epoch=?", (now, epoch))
    elif create:
        epoch = secrets.token_hex(16)
        db.execute("INSERT INTO chat_memory_rooms VALUES(?,?,?,?,?,?,?,?)", (epoch, *scope, now))
    else:
        return None
    if create:
        db.execute("INSERT OR IGNORE INTO chat_memory_participants(owner,epoch) VALUES(?,?)", (principal.on_behalf_of.id, epoch))
    return epoch


def _notes(db, owner, *, model_context=False):
    notes = []
    for row in db.execute("SELECT id,text FROM chat_memory_notes WHERE owner=? ORDER BY id", (owner,)):
        if contains_sensitive_text(row["text"]):
            if not model_context:
                notes.append({"id": row["id"], "text": _HIDDEN_NOTE})
        else:
            notes.append(dict(row))
    return notes


def snapshot(principal, room):
    store = chat_links._store()
    with store.transaction() as db:
        if not chat_authority.current_in(db, store, principal):
            return MemorySnapshot("", [], [])
        epoch = _room(db, principal, room, _now(), create=True, inbound=True)
        turns = [{"question": r["question"], "reply": r["reply"], "refs": json.loads(r["refs"]),
                  "from_feed": bool(r["from_feed"])}
                 for r in db.execute("SELECT question,reply,refs,from_feed FROM chat_memory_turns WHERE epoch=? ORDER BY id", (epoch,))
                 if not (_private_identifier_or_credential(r["question"]) or _private_identifier_or_credential(r["reply"]))]
        notes = [] if principal.group_id else _notes(db, principal.on_behalf_of.id, model_context=True)
        return MemorySnapshot(epoch, turns, notes)


def _current(db, store, principal, room, epoch):
    return bool(epoch and chat_authority.current_in(db, store, principal)
                and _room(db, principal, room, _now(), create=False) == epoch)


def is_current(principal, room, epoch):
    store = chat_links._store()
    with store.transaction() as db:
        return _current(db, store, principal, room, epoch)


def _safe_turn(question, reply, refs):
    if question is None:
        return None
    references = []
    for ref in refs:
        if not isinstance(ref, dict) or ref.get("kind") not in _REF_KINDS:
            return None
        raw_id = ref.get("id")
        if type(raw_id) not in {str, int}:
            return None
        item_id = str(raw_id)
        if not re.fullmatch(r"[!-~]{1,200}", item_id) or len(references) >= 50:
            return None
        references.append({"kind": ref["kind"], "id": item_id})
    if references:
        from services.chat_conversation import ordinary_operator_text
        keep_question = (all(ref["kind"] == "proposal" for ref in references)
                         and ordinary_operator_text(question))
        question, reply = question if keep_question else "", "Showed referenced items."
    elif contains_sensitive_text(question) or contains_sensitive_text(reply):
        return None
    return question[:4000], reply[:8000], json.dumps(references, separators=(",", ":"))


def _insert_turn(db, epoch, data, *, from_feed=False):
    db.execute("INSERT INTO chat_memory_turns(epoch,question,reply,refs,from_feed) VALUES(?,?,?,?,?)",
               (epoch, *data, from_feed))
    db.execute("""DELETE FROM chat_memory_turns WHERE epoch=? AND from_feed=? AND id <=
        (SELECT id FROM chat_memory_turns WHERE epoch=? AND from_feed=? ORDER BY id DESC LIMIT 1 OFFSET ?)""",
               (epoch, from_feed, epoch, from_feed, FEED_LIMIT if from_feed else TURN_LIMIT))


def append(principal, room, epoch, question, reply, refs=()):
    store = chat_links._store()
    with store.transaction() as db:
        if not _current(db, store, principal, room, epoch):
            return False
        data = _safe_turn(question, reply, refs)
        if data is None:
            return False
        _insert_turn(db, epoch, data)
        return True


def record_feed_in(db, store, principal, room, item_id, *, grouped=False):
    """Remember an acknowledged delivery inside its existing transaction."""
    if not chat_authority.current_in(db, store, principal):
        return False
    epoch = _room(db, principal, room, _now(), create=True)
    data = _safe_turn("", "", [{"kind": "feed_batch" if grouped else "feed_call", "id": item_id}])
    if data is None:
        return False
    _insert_turn(db, epoch, data, from_feed=True)
    return True


def stage_in(db, store, principal, room, epoch, digest, question, reply, refs=()):
    """Bind a private reply to the existing, hashed ten-minute delivery receipt."""
    if not _current(db, store, principal, room, epoch):
        return False
    data = _safe_turn(question, reply, refs)
    db.execute("INSERT INTO chat_memory_pending(digest,epoch,question,reply,refs) VALUES(?,?,?,?,?)",
               (digest, epoch, *(data if data is not None else (None, None, None))))
    return True


def check_delivery_in(db, store, principal, room, digest, *, delivered):
    pending = db.execute("SELECT epoch,question,reply,refs FROM chat_memory_pending WHERE digest=?", (digest,)).fetchone()
    if pending is None:
        # This receipt predates memory or is for an exchange without conversation context.
        return True
    epoch = pending["epoch"]
    if not _current(db, store, principal, room, epoch):
        return False
    if delivered and pending["question"] is not None:
        _insert_turn(db, epoch, (pending["question"], pending["reply"], pending["refs"]))
        db.execute("UPDATE chat_memory_pending SET question=NULL,reply=NULL,refs=NULL WHERE digest=?", (digest,))
    return True


def forget(principal, room):
    store = chat_links._store()
    with store.transaction() as db:
        if not chat_authority.current_in(db, store, principal):
            return False
        db.execute("""DELETE FROM chat_memory_rooms WHERE channel=? AND binding=? AND room=?
            AND direct_owner=? AND group_id=?""", _scope(principal, room)[:5])
        return True


def extract_note(message):
    if not isinstance(message, str):
        return None
    message = message.strip()
    prefix = _REMEMBER.match(message)
    return message[prefix.end():] if prefix else None


def _card(text):
    for match in _CARD_DIGITS.finditer(text):
        digits = [int(d) for d in match.group() if d.isdigit()]
        total = sum(d if i % 2 == 0 else (2*d - 9 if d > 4 else 2*d) for i, d in enumerate(reversed(digits)))
        if total % 10 == 0:
            return True
    return False


def _private_identifier_or_credential(text):
    if _BARE_CREDENTIAL.search(text) or _SSN.search(text):
        return True
    for match in _IBAN.finditer(text):
        # A following word can look like another four-character account group.
        groups = match.group().upper().split()
        while groups:
            candidate = "".join(groups)
            if len(candidate) < 15:
                break
            rotated = candidate[4:] + candidate[:4]
            if int("".join(str(int(c, 36)) for c in rotated)) % 97 == 1:
                return True
            groups.pop()
    return False


def contains_sensitive_text(text):
    return bool(credential_spans(text, template=True) or _SECRET_NAME.search(text) or _SECRET_TOKEN.search(text) or _card(text) or _private_identifier_or_credential(text))


def save_note(principal, user_message, text):
    if not isinstance(text, str) or not text or extract_note(user_message) != text or _CONTROL.search(text):
        raise ValueError("To save a note, type Remember followed by the exact words to keep.")
    if len(text) > 300:
        raise ValueError("A saved note can contain up to 300 characters.")
    if contains_sensitive_text(text):
        raise ValueError("This looks like a credential, bank or payment card number, or personal identifier. Remove it before saving the note.")
    store = chat_links._store()
    with store.transaction() as db:
        if principal.group_id or not chat_authority.current_in(db, store, principal):
            raise ValueError("Save notes in your own linked direct chat.")
        owner = principal.on_behalf_of.id
        existing = db.execute("SELECT id,text FROM chat_memory_notes WHERE owner=? AND text=?", (owner, text)).fetchone()
        if existing:
            return dict(existing)
        if db.execute("SELECT COUNT(*) FROM chat_memory_notes WHERE owner=?", (owner,)).fetchone()[0] >= NOTE_LIMIT:
            raise ValueError("You have 50 saved notes. Forget a note before adding another.")
        db.execute("""INSERT INTO chat_memory_note_sequence VALUES(?,1)
            ON CONFLICT(owner) DO UPDATE SET last_id=last_id+1""", (owner,))
        note_id = db.execute("SELECT last_id FROM chat_memory_note_sequence WHERE owner=?", (owner,)).fetchone()[0]
        db.execute("INSERT INTO chat_memory_notes(owner,id,text) VALUES(?,?,?)", (owner, note_id, text))
        return {"id": note_id, "text": text}


def list_notes(principal):
    store = chat_links._store()
    with store.transaction() as db:
        return _notes(db, principal.on_behalf_of.id) if not principal.group_id and chat_authority.current_in(db, store, principal) else []


def notes_for_account(owner):
    with chat_links._store().transaction() as db:
        return _notes(db, owner) if chat_links._enabled(db, owner) else []


def _delete_note(db, owner, note_id):
    if type(note_id) is not int or not 0 < note_id < 2**63:
        return False
    deleted = db.execute("DELETE FROM chat_memory_notes WHERE owner=? AND id=?", (owner, note_id)).rowcount
    if deleted:
        # A pending model answer may have seen this note before deletion. Its
        # old room epoch must never publish it or reintroduce it into history.
        db.execute("DELETE FROM chat_memory_rooms WHERE direct_owner=?", (owner,))
    return bool(deleted)


def delete_note(principal, note_id):
    store = chat_links._store()
    with store.transaction() as db:
        return bool(not principal.group_id and chat_authority.current_in(db, store, principal)
                    and _delete_note(db, principal.on_behalf_of.id, note_id))


def delete_account_note(owner, note_id):
    with chat_links._store().transaction() as db:
        return bool(chat_links._enabled(db, owner) and _delete_note(db, owner, note_id))
