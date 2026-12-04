"""Actions issued to one linked account from its own call feed."""

import asyncio
from dataclasses import dataclass, replace
import hashlib
import re
import secrets
import time

from services import call_cards, call_notes, chat_authority, chat_call_feed, chat_links


_HANDLE = re.compile(r"[a-f0-9]{32}")
_ACTION = re.compile(r"/?call\s+([a-z]+)\s+([a-f0-9]{32})(?:\s+([\s\S]+))?", re.IGNORECASE)
_PLAIN_ACTION = re.compile(r"call\s+(?:open|list|transcript|listen|note|share|save|details)(?:\s|$)", re.IGNORECASE)
UNAVAILABLE = "This call or card is no longer available in this chat. Open AVA Call History to find the call."
HELP = "Use the call card to open the transcript, listen, or add a note. Send /feed to manage this chat’s feed."
CHANNEL = {"telegram": "Telegram", "slack": "Slack", "whatsapp": "WhatsApp"}
BUTTON_CHANNELS = frozenset({"telegram", "slack"})


@dataclass(frozen=True)
class Reference:
    token: str
    record_id: str
    purpose: str
    parent: str | None
    offset: int


@dataclass(frozen=True)
class Reply:
    body: dict
    protection: str | None = None
    memory_calls: tuple[str, ...] = ()


def is_command(text, *, exact=False):
    text = text.strip()
    plain = _ACTION.fullmatch(text) if exact else _PLAIN_ACTION.match(text)
    return bool(re.match(r"/call(?:\s|$)", text, re.IGNORECASE) or plain)


def command_hint(actor):
    return "call" if actor.channel == "slack" else "/call"


def now():
    return int(time.time())


def migrate(db):
    db.execute("""CREATE TABLE IF NOT EXISTS call_feed_references(
        token TEXT PRIMARY KEY, link_id TEXT NOT NULL, scope TEXT NOT NULL,
        record_id TEXT NOT NULL, purpose TEXT NOT NULL, parent TEXT,
        transcript_offset INTEGER NOT NULL, expires INTEGER NOT NULL
    )""")
    db.execute("""CREATE INDEX IF NOT EXISTS call_feed_refs_link_expiry
        ON call_feed_references(link_id,expires)""")
    db.execute("""CREATE TABLE IF NOT EXISTS call_feed_disclosures(
        link_id TEXT PRIMARY KEY, scope TEXT NOT NULL
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS call_feed_reply_guards(
        receipt TEXT PRIMARY KEY, scope TEXT NOT NULL, mode TEXT NOT NULL, expires INTEGER NOT NULL
    )""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS call_feed_action_unlink
        AFTER DELETE ON chat_links BEGIN
          DELETE FROM call_feed_references WHERE link_id=OLD.id;
          DELETE FROM call_feed_disclosures WHERE link_id=OLD.id;
        END""")


def _scope(actor):
    return f"{actor.installation_binding}:{actor.account_version}:{actor.access_version}"


def bind_reference(db, actor, record_id, now, *, purpose="call", parent=None, offset=0):
    if (
        actor.audience != "direct"
        or not actor.has("calls.read")
        or not isinstance(record_id, str)
        or not 1 <= len(record_id) <= 256
    ):
        return None
    token = secrets.token_hex(16)
    db.execute("DELETE FROM call_feed_references WHERE link_id=? AND expires<=?", (actor.link_id, now))
    db.execute("""INSERT INTO call_feed_references VALUES(?,?,?,?,?,?,?,?)""", (
        token, actor.link_id, _scope(actor), record_id, purpose, parent, offset,
        now + (7 * 86400 if purpose == "call" else 600),
    ))
    # Keep enough for several days of ordinary use, including overflow pages.
    db.execute("""DELETE FROM call_feed_references WHERE link_id=? AND rowid <= (
        SELECT rowid FROM call_feed_references WHERE link_id=? ORDER BY rowid DESC LIMIT 1 OFFSET 2048
    )""", (actor.link_id, actor.link_id))
    return token


def _lookup(db, actor, token, stamp):
    row = db.execute("""SELECT token,record_id,purpose,parent,transcript_offset
        FROM call_feed_references WHERE token=? AND link_id=? AND scope=? AND expires>?""",
        (token, actor.link_id, _scope(actor), stamp)).fetchone()
    return Reference(*row) if row else None


def resolve(actor, token, *, stamp=None):
    if actor.audience != "direct" or not _HANDLE.fullmatch(token):
        return None
    store = chat_links._store()
    with store.transaction() as db:
        if chat_authority.current_in(db, store, actor):
            return _lookup(db, actor, token, stamp if stamp is not None else now())
    return None


def card_call(actor, value):
    """The public call id behind a card token this viewer was given, or None.

    A token is the value after ``/call open`` (or any button token for the same call). It resolves only
    in the chat it was minted for, while that chat's authority is current and the viewer may read the call.
    """
    if not isinstance(value, str) or not _HANDLE.fullmatch(value) or not getattr(actor, "link_id", ""):
        return None
    ref = resolve(actor, value)
    if ref is None or ref.purpose == "alert_history":
        return None
    from services.chat_conversation import call_ids
    return call_ids(actor, [{"kind": "feed_call", "id": ref.record_id}]).get(("feed_call", ref.record_id))


def button(action, label, token):
    digest = hashlib.sha256(f"{action}:{token}".encode("ascii")).hexdigest()
    return {"action": action, "label": label, "item_id": token, "version": 1, "hash": digest}


def _card(kind, fields, buttons):
    return {"kind": "card", "card": {"kind": kind, "fields": fields, "buttons": buttons}}


def _text(text):
    return Reply({"kind": "text", "text": text})


def menu(message):
    labels = (
        ("feed_every", "Every call"),
        ("feed_missed", "Only missed and failed"),
        ("feed_digest", "Digest only"),
        ("feed_quiet", "Quiet hours"),
    )
    return _card("feed_settings", [["Call feed", message]], [button(a, b, "0" * 32) for a, b in labels])


def for_delivery(db, actor, card, occurrence, now):
    record_id = card.pop("_record_id", None)
    available_recording = card.pop("_has_recording", False)
    if not record_id or not actor.has("calls.content") or actor.audience != "direct":
        return card
    token = bind_reference(db, actor, record_id, now)
    if token is None:
        return card
    card["buttons"] = [button("call_transcript", "Full summary and transcript", token)]
    if available_recording:
        card["buttons"].append(button("call_listen", "Listen", token))
    card["buttons"].append(button("call_note", "Add note or follow-up", token))
    if actor.channel not in BUTTON_CHANNELS:
        # Telegram and Slack keep their buttons; numbered choices expire, so name the command there.
        card["fields"] = [*card["fields"], ["Open again", f"Send {command_hint(actor)} open {token} if these choices expire."]]
    return card


def stage_reply(db, actor, digest, mode, stamp):
    if mode is None:
        return
    db.execute("DELETE FROM call_feed_reply_guards WHERE expires<=?", (stamp,))
    db.execute("INSERT INTO call_feed_reply_guards VALUES(?,?,?,?)",
               (digest, _scope(actor), mode, stamp + 600))


def check_reply(db, actor, digest, *, delivered):
    row = db.execute("SELECT scope,mode,expires FROM call_feed_reply_guards WHERE receipt=?", (digest,)).fetchone()
    if row is None:
        return True
    if row["mode"].startswith("pbx_alert_details:"):
        from services import chat_pbx_alert_details
        return (row["expires"] > now() and row["scope"] == _scope(actor)
                and chat_pbx_alert_details.check_delivery(db,actor,row["mode"],now(),delivered=delivered))
    if actor.audience != "direct" or not actor.has("calls.content") or row["scope"] != _scope(actor):
        return False
    if row["mode"].startswith("alert_history:"):
        from services import chat_alert_history_details
        if not chat_alert_history_details.check_delivery(db, actor, row["mode"], now()):
            return False
    if delivered:
        if row["mode"] == "notice":
            db.execute("""INSERT INTO call_feed_disclosures VALUES(?,?)
                        ON CONFLICT(link_id) DO UPDATE SET scope=excluded.scope""",
                        (actor.link_id, _scope(actor)))
        db.execute("DELETE FROM call_feed_reply_guards WHERE receipt=?", (digest,))
    return True


def _token_for(actor, ref, purpose, *, offset=0):
    store = chat_links._store()
    with store.transaction() as db:
        if chat_authority.current_in(db, store, actor):
            return bind_reference(db, actor, ref.record_id, now(),
                                  purpose=purpose, parent=ref.token, offset=offset)
    return None


def _disclosed(actor):
    store = chat_links._store()
    with store.transaction() as db:
        return bool(
            chat_authority.current_in(db, store, actor)
            and db.execute("SELECT 1 FROM call_feed_disclosures WHERE link_id=? AND scope=?",
                           (actor.link_id, _scope(actor))).fetchone()
        )


def _content():
    from services import call_feed_content

    return call_feed_content


async def _transcript(actor, ref, offset):
    service = _content()
    page = await asyncio.to_thread(service.transcript_page, ref.record_id, actor, offset=offset)
    if not page:
        return _text("AVA could not find a saved transcript. Open the call in AVA Call History to check what was recorded.")
    parts = []
    if not offset:
        summary = await service.summary(ref.record_id, actor)
        if summary and isinstance(summary.get("text"), str):
            parts.append(summary["text"][:1000])
    parts.append(page["text"][:2000])
    if page["next_offset"] is not None:
        parts.append(f"To read the next part, send {command_hint(actor)} transcript {ref.token} {page['next_offset']}.")
    return Reply({"kind": "text", "text": "\n\n".join(parts)}, "private")


async def _recording(actor, ref):
    result = await asyncio.to_thread(_content().recording, ref.record_id, actor)
    if result is None:
        return _text("AVA could not find a saved recording. Open the call in AVA Call History to check recording availability.")
    if result["kind"] == "audio":
        return Reply(result, "private")
    if result.get("url"):
        text = f"{result['reason']} Open or copy the link and sign in as the account linked to this chat.\n{result['url']}"
    else:
        text = (f"{result['reason']} Sign in to your AVA site, then open this path on that site.\n"
                f"{result['path']}")
    return Reply({"kind": "text", "text": text}, "private")


async def dispatch(actor, text):
    if actor.audience != "direct" or not actor.has("calls.read"):
        return _text("Call actions need your linked direct chat. Open the bot’s direct chat and use its call card.")
    match = _ACTION.fullmatch(text.strip())
    if not match:
        return _text(HELP)
    command, token, args = match.groups()
    command, token = command.casefold(), token.casefold()
    hint = command_hint(actor)
    if command == "list" and args is None:
        shown = []
        result = await asyncio.to_thread(chat_call_feed.list_batch, actor, token, shown=shown)
        return Reply(result, memory_calls=tuple(shown)) if result else _text(UNAVAILABLE)
    ref = await asyncio.to_thread(resolve, actor, token)
    if ref is None:
        return _text(UNAVAILABLE)
    if ref.purpose == "alert_history":
        from services import chat_alert_history_details
        return await asyncio.to_thread(chat_alert_history_details.details, actor, ref, command, args, now())
    result = await _dispatch_ref(actor, ref, command, args, hint)
    # Retain only the independently checked call reference. A form token,
    # saved note, transcript, audio path or recording never enters memory.
    return replace(result, memory_calls=(ref.record_id,))


async def _dispatch_ref(actor, ref, command, args, hint):
    token = ref.token
    if command == "open" and ref.purpose == "call" and args is None:
        call = await asyncio.to_thread(call_cards.read_call, ref.record_id, actor)
        if call is None:
            return _text(UNAVAILABLE)
        summary = await call_cards.summarize_call(call, actor)
        card = call_cards.build_card(call, actor, summary=summary)
        if card is None:
            return _text(UNAVAILABLE)
        available = actor.has("calls.content") and await asyncio.to_thread(_content().has_recording, ref.record_id, actor)
        if actor.has("calls.content"):
            card["buttons"] = [button("call_transcript", "Full summary and transcript", ref.token),
                               button("call_note", "Add note or follow-up", ref.token)]
            if available:
                card["buttons"].insert(1, button("call_listen", "Listen", ref.token))
        return Reply({"kind": "card", "card": card}, "private" if actor.has("calls.content") else None)
    if not actor.has("calls.content"):
        return _text("Call details require call content access. Ask your AVA administrator to check your permissions.")
    if command == "save" and ref.purpose == "note" and args is not None:
        parts = args.split(maxsplit=1)
        kind = parts[0].casefold()
        types = {"note": "note", "follow-up": "follow_up", "call-back": "call_back"}
        if len(parts) != 2 or kind not in types:
            return _text(f"Send {hint} save {token} note followed by your note, or choose follow-up or call-back.")
        try:
            await asyncio.to_thread(
                call_notes.add_chat_note, actor, ref.record_id, parts[1],
                kind=types[kind], request_id=ref.token,
            )
        except call_notes.ReusedForm:
            return _text("This form already saved a different entry. Edit it in Call History or open the card to start a new entry.")
        except (call_notes.Forbidden, call_notes.Missing, call_notes.Conflict, call_notes.Invalid):
            return _text("AVA could not save this note. Open the call in AVA to check access, then try a new note.")
        return _text("Saved in Call History. Open the call in AVA to see or edit the entry.")
    if command == "note" and ref.purpose == "call" and args is None:
        form = await asyncio.to_thread(_token_for, actor, ref, "note")
        if form:
            return _text(
                f"Send {hint} save {form} note followed by your text. "
                "Use follow-up or call-back in place of note to keep the item open in your digest."
            )
        return _text(UNAVAILABLE)
    if command == "share" and ref.purpose in {"transcript", "listen"} and args is None:
        disclosed = await asyncio.to_thread(_disclosed, actor)
        if not disclosed:
            return _text("Read the privacy notice in this chat and use its Share button to continue.")
        return (
            await _transcript(actor, Reference(ref.parent, ref.record_id, "call", None, 0), ref.offset)
            if ref.purpose == "transcript" else await _recording(actor, ref)
        )
    if command not in {"transcript", "listen"} or ref.purpose != "call":
        return _text(HELP)
    if args is not None and (command != "transcript" or not re.fullmatch(r"[0-9]{1,6}", args)):
        return _text(HELP)
    offset = int(args) if args is not None else 0
    if not await asyncio.to_thread(_disclosed, actor):
        consent = await asyncio.to_thread(_token_for, actor, ref, command, offset=offset)
        if not consent:
            return _text(UNAVAILABLE)
        message = f"{CHANNEL[actor.channel]} can store transcript or recording content sent here. {call_cards.CARD_EXPLANATION} Tap Share to continue, or open the call privately in AVA Call History."
        return Reply(_card("feed_disclosure", [["Sharing call contents", message]],
                           [button("call_share", "Share in this chat", consent)]), "notice")
    return await _transcript(actor, ref, offset) if command == "transcript" else await _recording(actor, ref)
