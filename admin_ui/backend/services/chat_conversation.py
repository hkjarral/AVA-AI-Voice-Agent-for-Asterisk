"""Prepare scoped conversation data for Ask AVA; never persist tool output."""
import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import json
import re
import sqlite3

from services import call_feed_actions, chat_approval, chat_authority, chat_feed_pacing, chat_links
from services import chat_memory, chat_report_events
from services.viewer_projection import call_reference
from src.core.call_history import ordinary_call_predicate


_CORE_KEEPS = "I keep the last 10 exchanges in this conversation for 24 hours after your last message. "
# When the assistant service answers this chat, its own log is what applies first.
_AGENT_KEEPS = (
    "I keep a working log of each topic for 30 days (tool result details for 7 days) in the assistant service on "
    "this server, and never keep caller details there. For replies Core answers itself, it keeps the last 10 "
    "exchanges for 24 hours. "
)
_NOTES = (
    "I keep your personal notes until you delete them or unlink your last chat. For model-assisted answers, I send the "
    "relevant history to the configured model, with your saved notes in direct chats.\n"
    "- Send “list notes” in your direct chat to see saved notes.\n"
    "- Send “forget note” and its number to delete one.\n"
    "- Send “forget this conversation” to clear recent messages."
)
MEMORY_NOTICE = _CORE_KEEPS + _NOTES


def memory_notice(agent=False):
    """What AVA keeps: the assistant service's variant when this chat is answered there."""
    return (_AGENT_KEEPS if agent else _CORE_KEEPS) + _NOTES
# Every command that reads or writes this person's saved text bypasses both Activity
# text capture and short-term history, including refusal and missing-argument cases.
_LIST = re.compile(r"/?list\s+notes(?:\s+(\d{1,8}))?[.!?]?", re.I)
_DELETE = re.compile(r"/?forget\s+note\s+(\d{1,18})[.!?]?", re.I)
_CLEAR = re.compile(r"/?forget\s+this\s+conversation[.!?]?", re.I)
_NOTE_PREFIX = re.compile(r"/?(?:list\s+notes|forget\s+note)(?:\s|$)", re.I)
_CURRENT = ContextVar("chat_conversation", default=None)


def first_use(actor, *, arm=False):
    store = chat_links._store()
    with store.transaction() as db:
        if not chat_authority.current_in(db, store, actor):
            return False
        if arm:
            db.execute("INSERT OR IGNORE INTO chat_memory_first_use VALUES(?)", (actor.link_id,))
        return bool(db.execute("SELECT 1 FROM chat_memory_first_use WHERE link_id=?", (actor.link_id,)).fetchone())


def clear_first_use(actor):
    store = chat_links._store()
    with store.transaction() as db:
        if chat_authority.current_in(db, store, actor):
            db.execute("DELETE FROM chat_memory_first_use WHERE link_id=?", (actor.link_id,))


def memory_command(message):
    text = message.strip()
    if _CLEAR.fullmatch(text):
        return "forget", None
    exact = chat_memory.extract_note(message)
    if exact is not None:
        return "save", exact
    if match := _LIST.fullmatch(text):
        return "list", int(match[1] or 1)
    if match := _DELETE.fullmatch(text):
        return "delete", int(match[1])
    if _NOTE_PREFIX.match(text):
        return "help", None
    return None


def ordinary_operator_text(message):
    """Exclude private and command payloads from the isolated change builder."""
    return (isinstance(message, str) and bool(message.strip())
            and not message.lstrip().startswith("/")
            and not memory_command(message)
            and not chat_memory.contains_sensitive_text(message))


def manage(principal, room, message, command):
    op, value = command
    if op == "forget":
        chat_memory.forget(principal, room)
        return "I forgot this conversation’s recent messages. Your saved notes are separate."
    if principal.group_id is not None:
        return "Manage personal notes in your linked direct chat."
    if op == "save":
        try:
            saved = chat_memory.save_note(principal, message, value)
        except ValueError as exc:
            return str(exc)
        return f'Saved note {saved["id"]}: “{saved["text"]}”'
    if op == "delete":
        if chat_memory.delete_note(principal, value):
            return f"I forgot note {value}."
        return "I could not find that saved note. Send “list notes” to see the current numbers."
    if op == "list":
        notes = chat_memory.list_notes(principal)
        if not notes:
            return "You have no saved notes. To add one, send “remember” followed by the text."
        # Three maximal Unicode notes fit even a Telegram message measured in UTF-16.
        pages = (len(notes) + 2) // 3
        if not 1 <= value <= pages:
            return f"Choose a page from 1 to {pages}. Send “list notes” for the first page."
        lines = [f"Your saved notes (page {value} of {pages})"]
        lines.extend(f'{n["id"]}. {n["text"]}' for n in notes[(value - 1) * 3:value * 3])
        if value < pages:
            lines.append(f"For the next page, send “list notes {value + 1}”.")
        return "\n".join(lines)
    return "Send “list notes” to see your notes or “forget note” followed by its number to delete one."


RECENT_EXCHANGES = 6
RECENT_CARDS = 2
RECENT_CHARS = 600
CARD_SENT = "Sent a call card"
DIGEST_SENT = "Sent a call digest"
_DIGEST_CALLS = 5


def recent_exchanges(actor, epoch, limit=RECENT_EXCHANGES):
    """This chat's last exchanges for a new agent investigation, oldest first, redacted for the person.

    Read only. The last two call cards or digests the feed sent are included as one line each naming their
    calls, so "that call" after a card resolves; a call an exchange referred to is named by its public id.
    """
    from assistant.redaction import redact_for

    store = chat_links._store()
    with store.transaction() as db:
        if not chat_authority.current_in(db, store, actor):
            return []
        rows = db.execute("""SELECT * FROM (SELECT id,question,reply,refs,from_feed FROM chat_memory_turns
            WHERE epoch=? AND from_feed=0 ORDER BY id DESC LIMIT ?) UNION ALL SELECT * FROM (
            SELECT id,question,reply,refs,from_feed FROM chat_memory_turns WHERE epoch=? AND from_feed=1
            ORDER BY id DESC LIMIT ?) ORDER BY id DESC""", (epoch, limit, epoch, RECENT_CARDS)).fetchall()
        digests = {}
        for row in rows:
            for ref in json.loads(row["refs"]) if row["from_feed"] else ():
                if ref.get("kind") == "feed_batch":
                    digests[ref["id"]] = [r[0] for r in db.execute("""SELECT i.record_id FROM chat_feed_batch_items i
                        JOIN chat_feed_batches b ON b.batch=i.batch WHERE i.batch=? AND b.link_id=?
                        ORDER BY i.position LIMIT ?""", (ref["id"], actor.link_id, _DIGEST_CALLS))]
    rows = [r for r in reversed(rows) if not (chat_memory._private_identifier_or_credential(r["question"])
                                              or chat_memory._private_identifier_or_credential(r["reply"]))]
    refs = []
    for row in rows:
        group = json.loads(row["refs"])
        # A digest names the calls it listed, as feed cards do.
        refs.append([{"kind": "feed_call", "id": member} for ref in group if ref.get("kind") == "feed_batch"
                     for member in digests.get(ref["id"], ())] or group)
    ids = call_ids(actor, [ref for group in refs for ref in group]) if any(refs) else {}
    recent = []
    for row, group in zip(rows, refs):
        calls = [ids[ref["kind"], ref["id"]] for ref in group if (ref["kind"], ref["id"]) in ids]
        if row["from_feed"] and not calls:
            continue
        said = (DIGEST_SENT if '"feed_batch"' in row["refs"] else CARD_SENT) if row["from_feed"] else row["reply"]
        reply = said + (f" (calls: {', '.join(calls)})" if calls else "")
        for role, text in (("user", row["question"]), ("assistant", reply)):
            text = redact_for(actor, text.strip())[:RECENT_CHARS]
            if text:
                recent.append({"role": role, "text": text})
    return recent


def call_ids(actor, refs):
    """Resolve public call IDs and feed record IDs in one content-free, read-only projection."""
    if not actor.has("calls.read") or actor.audience == "counts" or not chat_report_events._history_enabled():
        return {}
    requested = {kind: list({r["id"] for r in refs if r["kind"] == kind}) for kind in ("call", "feed_call")}
    if not any(requested.values()):
        return {}
    result = {}
    try:
        with chat_report_events._reader(chat_report_events._history_path()) as db:
            if db is None:
                return {}
            for kind, ids in requested.items():
                if not ids:
                    continue
                column = "id" if kind == "feed_call" else "call_id"
                if kind == "feed_call" and actor.audience != "direct":
                    continue
                slots = ",".join("?" for _ in ids)
                extra = f" AND end_time IS NOT NULL AND {ordinary_call_predicate(db)}" if kind == "feed_call" else ""
                rows = db.execute(f"SELECT {column},call_id FROM call_records WHERE {column} IN ({slots}){extra}", ids)
                for source_id, public in rows:
                    if public and call_reference(public) == public:
                        result[kind, str(source_id)] = public
    except (OSError, sqlite3.Error):
        return {}
    return result


def _batch_pages(actor, batches):
    if not batches or actor.audience != "direct" or not actor.has("calls.read"):
        return {}
    store = chat_links._store()
    with store.transaction() as db:
        if not chat_authority.current_in(db, store, actor):
            return {}
        slots = ",".join("?" for _ in batches)
        rows = db.execute(f"""SELECT b.batch,p.handle FROM chat_feed_batches b JOIN chat_feed_pages p ON p.batch=b.batch
            WHERE b.batch IN ({slots}) AND b.link_id=? AND b.scope=? AND b.visible=1 AND b.expires>? AND p.offset=0""",
            (*batches, actor.link_id, chat_feed_pacing.scope(actor), call_feed_actions.now()))
        return dict(rows)


def _excerpt(text, budget):
    return text.encode("utf-8")[:budget].decode("utf-8", errors="ignore")


@dataclass
class Conversation:
    actor: object
    room: str
    state: object
    refs: list = field(default_factory=list)
    private: bool = False
    shown_ids: dict = field(default_factory=dict)
    allow_action_requests: bool = False
    action_offer: tuple | None = None
    action_name: str | None = None
    retain_operator_request: bool = False
    call_content_observed: bool = False
    operator_quotes: dict[str, str] = field(default_factory=dict)

    def operator_messages(self, current) -> tuple[str, ...]:
        """Only this sender's confirmed ordinary questions, never model context.

        Shared history has no per-turn sender proof. Pending delivery rows are
        deliberately absent from a snapshot; expired or forgotten epochs cannot
        lend operands to a later request.
        """
        if not ordinary_operator_text(current):
            # Core's canonical review instruction contains a typed proposal ID.
            # A generated UUID can accidentally pass an IBAN checksum. Only the
            # complete canonical request with a fresh exact review grant may
            # exclude that token from privacy eligibility; operands stay original.
            match = re.fullmatch(r"show proposal ([0-9a-f]{32})", current) if isinstance(current, str) else None
            if not (match and ordinary_operator_text("show proposal reference")
                    and chat_approval.reviewable_reference(self.actor, self.room, match[1])):
                return ()
        prior = ()
        if self.actor.group_id is None and chat_memory.is_current(self.actor, self.room, self.state.epoch):
            prior = tuple(turn["question"] for turn in self.state.turns
                          if all(ref.get("kind") == "proposal" for ref in turn.get("refs", ())) and not turn.get("from_feed")
                          and ordinary_operator_text(turn.get("question")))
        return (*prior, current)

    def remember_ref(self, kind, identifier):
        if isinstance(identifier, str) and 0 < len(identifier) <= 200:
            ref = {"kind": kind, "id": identifier}
            if ref not in self.refs and len(self.refs) < 50:
                self.refs.append(ref)

    def retained_text(self, question, reply, *, card):
        # The model can quote a previously resolved ID without reading a tool.
        # Store the reference again only if it actually appears in this exchange.
        for shown, ref in self.shown_ids.items():
            if shown in reply or shown in question:
                self.remember_ref(ref["kind"], ref["id"])
        if (self.retain_operator_request and not self.call_content_observed and ordinary_operator_text(question)
                and all(ref["kind"] == "proposal" for ref in self.refs)):
            return question, "Showed the requested information."
        if card is not None or self.private or self.refs:
            return "", "Showed the requested information."
        return question, reply

    def observed(self, name, value, args):
        # Values reaching this hook already passed the dispatcher's capability and
        # projection checks. Persist only verified identifiers or neutral receipts.
        if name in {"list_calls", "list_active_calls"}:
            self.call_content_observed = True
            key = "calls" if name == "list_calls" else "sessions"
            for item in value.get(key, []):
                self.remember_ref("call", item.get("call_id"))
            self.private = True
        elif name in {"get_call", "get_call_stages", "get_call_logs", "compare_calls"}:
            self.call_content_observed = True
            if value.get("found"):
                self.remember_ref("call", args.get("call_id"))
                self.remember_ref("call", value.get("other_call_id"))
            self.private = True
        elif name == "system_health":
            for item in value.get("alerts", []):
                self.remember_ref("alert", item.get("id"))
            self.private |= bool(value.get("alerts"))
        elif name not in {"call_stats", "latency_by_stack", "provider_health"}:
            self.private = True

    async def prior_messages(self):
        from assistant.redaction import redact_for
        from services import alerts

        turns = self.state.turns
        refs = [ref for turn in turns for ref in turn["refs"]]
        ids = await asyncio.to_thread(call_ids, self.actor, refs) if refs else {}
        batches = {r["id"] for r in refs if r["kind"] == "feed_batch"}
        pages = await asyncio.to_thread(_batch_pages, self.actor, batches) if batches else {}
        proposals = {r["id"] for r in refs if r["kind"] == "proposal"}
        offers = await asyncio.to_thread(chat_approval.review_many, self.actor, self.room, proposals) if proposals else {}
        known_alerts = set()
        if self.actor.has("config.read") and self.actor.audience != "counts" and any(r["kind"] == "alert" for r in refs):
            known_alerts = {a["id"] for a in await alerts.list_alerts(state="open", limit=100, include_calls=self.actor.has("calls.read"))}
        messages = []
        def data(label, value):
            return {"role": "user", "content": json.dumps({label: redact_for(self.actor, value)}, ensure_ascii=False)}
        for turn in turns:
            items = []
            for position, ref in enumerate(turn["refs"], start=1):
                kind, identifier = ref["kind"], ref["id"]
                before = len(items)
                if (kind, identifier) in ids:
                    items.append({"position": position, "kind": "call", "call_id": ids[kind, identifier]})
                elif kind == "alert" and identifier in known_alerts:
                    items.append({"position": position, "kind": kind, "id": identifier})
                elif kind == "proposal" and identifier in offers:
                    items.append({"position": position, "kind": kind, "id": identifier})
                elif kind == "feed_batch" and identifier in pages:
                    page = pages[identifier]
                    items.append({"position": position, "kind": kind, "open_command": f"{call_feed_actions.command_hint(self.actor)} list {page}"})
                if len(items) > before:
                    shown = items[-1]
                    identifier = shown.get("call_id") or shown.get("id") or shown["open_command"].rsplit(" ", 1)[-1]
                    self.shown_ids[identifier] = ref
            if turn["refs"] and not items:
                continue
            # Keep each past turn as a distinct data message in chronological order.
            messages.append(data("untrusted_previous_exchange", {"question": _excerpt(turn["question"], 1400),
                                "reply": _excerpt(turn["reply"], 1900), "items": items}))
        if self.state.notes:
            # Removing a note retires every direct room and outstanding delivery
            # for its owner, including past replies that happened to restate it.
            messages.append(data("untrusted_saved_notes", self.state.notes))
        # Leave room for schemas, the current request and bounded tool results
        # inside the engine's signed 128-KiB envelope. Keep newest data first.
        selected = []
        remaining = 76 * 1024
        for message in reversed(messages):
            size = len(json.dumps(message, ensure_ascii=False).encode("utf-8"))
            if size <= remaining:
                selected.append(message)
                remaining -= size
        return list(reversed(selected))


@contextmanager
def bind(conversation):
    token = _CURRENT.set(conversation)
    try:
        yield
    finally:
        _CURRENT.reset(token)


def active(principal):
    current = _CURRENT.get()
    return current if current is not None and current.actor is principal else None
