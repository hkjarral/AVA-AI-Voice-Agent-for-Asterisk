"""Content from one finished call for a currently entitled linked chat."""

import asyncio
import base64
from collections import OrderedDict
from dataclasses import dataclass
import ipaddress
import os
import re
import secrets
import sqlite3
import threading
import time
from urllib.parse import urlsplit
import wave

from fastapi import HTTPException
from starlette.responses import Response

from assistant.redaction import redact_for
from services import call_cards, chat_authority
from services.chat_report_events import _history_enabled, _history_path, _reader
from src.core.call_history import ordinary_call_predicate

NATIVE_LIMIT = (
    64 * 1024
)  # Includes the WAV header. Base64 and receipt fit the signed 128 KiB reply.
PAGE_BYTES = 2000
_now = time.monotonic
_tickets = OrderedDict()
_lock = threading.Lock()


@dataclass(frozen=True)
class Ticket:
    expires: float
    actor: chat_authority.ChatPrincipal
    record_id: str
    identity: tuple


def _allowed(actor):
    return (
        getattr(actor, "on_behalf_of", None) is not None
        and actor.on_behalf_of.id != "recovery"
        and actor.audience in ("direct", "call_content")
        and actor.has("calls.read")
        and actor.has("calls.content")
        and _history_enabled()
        and chat_authority.current(actor)
    )


def _row(db, record_id, *, unique_native=False):
    if db is None or not isinstance(record_id, str) or not 1 <= len(record_id) <= 128:
        return None
    row = db.execute(
        f"""SELECT call_id,start_time FROM call_records
                    WHERE id=? AND end_time IS NOT NULL AND {ordinary_call_predicate(db)}
                    AND length(CAST(call_id AS BLOB)) BETWEEN 1 AND 128 AND length(start_time)<=64 LIMIT 1""",
        (record_id,),
    ).fetchone()
    if row and unique_native:
        # The recording naming convention uses the native call ID, which history allows to repeat.
        if (
            len(
                db.execute(
                    "SELECT 1 FROM call_records WHERE call_id=? LIMIT 2", (row["call_id"],)
                ).fetchall()
            )
            != 1
        ):
            return None
    return row


def _transcript(record_id, actor):
    if not _allowed(actor):
        return None
    with _reader(_history_path()) as db:
        if db is None:
            return None
        db.execute("BEGIN")
        if not _row(db, record_id):
            return None
        cols = {r[1] for r in db.execute("PRAGMA table_info(call_records)")}
        source = call_cards._bounded_private(db, cols, record_id, max_bytes=512 * 1024)
    if source is None:
        return "The stored call content exceeds the chat limit or could not be read. Open Call History in AVA."
    turns = source.get("conversation_history")
    if not isinstance(turns, list):
        return "No transcript was recorded for this call."
    messages = [
        {"role": t["role"], "content": t["content"]}
        for t in turns
        if isinstance(t, dict)
        and t.get("role") in ("user", "assistant")
        and isinstance(t.get("content"), str)
        and t["content"].strip()
    ]
    safe = redact_for(actor, messages, source=source)
    lines = []
    for turn, clean in zip(messages, safe):
        text = (
            " ".join(clean["content"].split())
            .replace("@", "＠")
            .replace("<", "‹")
            .replace(">", "›")
        )
        label = "Caller" if turn["role"] == "user" else "AVA"
        lines.append(f"{label}: {text}")
    return "\n".join(lines) or "No transcript was recorded for this call."


def transcript_page(record_id, actor, *, offset=0):
    if type(offset) is not int or not 0 <= offset <= 1024 * 1024:
        return None
    try:
        text = _transcript(record_id, actor)
        if not text or offset >= len(text):
            return None
        chunk = (
            text[offset : offset + PAGE_BYTES]
            .encode("utf8", "replace")[:PAGE_BYTES]
            .decode("utf8", "ignore")
        )
        next_offset = offset + len(chunk)
        return {"text": chunk, "next_offset": next_offset if next_offset < len(text) else None}
    except (OSError, sqlite3.Error, ValueError, RecursionError):
        return None


async def summary(record_id, actor):
    page = await asyncio.to_thread(transcript_page, record_id, actor)
    if not page:
        return None
    row = await asyncio.to_thread(call_cards.read_call, record_id, actor)
    if not row:
        return None
    selected = await call_cards.summarize_call(row, actor)
    if not await asyncio.to_thread(_allowed, actor):
        return None
    card = call_cards.build_card(row, actor, summary=selected)
    fields = dict(card["fields"])
    parts = [
        f"{k}: {fields[k]}"
        for k in ("Time", "Agent", "Duration", "Outcome", "Summary")
        if k in fields
    ]
    excerpt = page["text"][:420]
    if len(page["text"]) > 420 or page["next_offset"] is not None:
        excerpt += "…"
    return {"text": "\n".join(parts) + "\nRecorded excerpt: " + excerpt}


def recording_identity(st):
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def _base_url():
    raw = os.getenv("AVA_UI_BASE_URL", "")
    try:
        p = urlsplit(raw)
        if (
            not p.netloc
            or not p.hostname
            or p.username is not None
            or p.password is not None
            or p.path not in ("", "/")
            or p.query
            or p.fragment
            or re.search(r"[\s\\%]", raw)
        ):
            return None
        _ = p.port
        if p.scheme != "https":
            if p.scheme != "http" or not ipaddress.ip_address(p.hostname).is_loopback:
                return None
        if not re.fullmatch(r"[A-Za-z0-9.\[\]:-]+", p.netloc):
            return None
        return f"{p.scheme}://{p.netloc}"
    except ValueError:
        return None


def _issue(record_id, actor, identity, reason):
    now = _now()
    token = secrets.token_urlsafe(32)
    with _lock:
        while _tickets and (next(iter(_tickets.values())).expires <= now or len(_tickets) >= 2048):
            _tickets.popitem(last=False)
        _tickets[token] = Ticket(now + 600, actor, record_id, identity)
    path = "/call-recording#" + token
    base = _base_url()
    return {"kind": "link", "path": path, "url": (base + path) if base else None, "reason": reason}


def _native(record_id):
    with _reader(_history_path()) as db:
        if db is None:
            return None
        db.execute("BEGIN")
        row = _row(db, record_id, unique_native=True)
        return (row["call_id"], row["start_time"]) if row else None


def has_recording(record_id, actor):
    """Probe the authorized resolver and open descriptor without loading audio or minting a link."""
    from api import calls

    try:
        if not _allowed(actor):
            return False
        native = _native(record_id)
        if not native:
            return False
        path = calls._find_recording(*native)
        if not path:
            return False
        with calls._open_recording(path) as source:
            size = os.fstat(source.fileno()).st_size
            return size <= 256 * 1024 * 1024 and not calls._recording_empty(path, size)
    except (HTTPException, OSError, sqlite3.Error, ValueError):
        return False


def recording(record_id, actor):
    from api import calls

    try:
        if not _allowed(actor):
            return None
        native = _native(record_id)
        if not native:
            return None
        path = calls._find_recording(*native)
        if not path:
            return None
        with calls._open_recording(path) as source:
            identity = recording_identity(os.fstat(source.fileno()))
            size = identity[2]
            if size > 256 * 1024 * 1024 or calls._recording_empty(path, size):
                return None
            if (
                actor.channel == "telegram"
                and actor.audience == "direct"
                and actor.group_id is None
                and path.suffix.lower() == ".wav"
                and size <= NATIVE_LIMIT
            ):
                try:
                    with wave.open(source, "rb") as wav:
                        pcm = wav.getcomptype() == "NONE" and wav.getnframes() > 0
                except (wave.Error, EOFError):
                    pcm = False
                if pcm:
                    source.seek(0)
                    data = source.read(NATIVE_LIMIT + 1)
                    if (
                        len(data) != size
                        or recording_identity(os.fstat(source.fileno())) != identity
                    ):
                        return None
                    return {
                        "kind": "audio",
                        "filename": "call.wav",
                        "mime_type": "audio/wav",
                        "data": base64.b64encode(data).decode("ascii"),
                    }
            if actor.group_id is not None:
                reason = "Recordings in shared chats require your own AVA sign-in."
            elif actor.channel == "slack":
                reason = "Slack file uploads are disabled. Listen in AVA."
            elif actor.channel == "telegram" and size > NATIVE_LIMIT:
                reason = "The recording is too large to send in this chat. Listen in AVA."
            else:
                reason = "This recording format plays in AVA. Sign in to listen."
        return _issue(record_id, actor, identity, reason)
    except (HTTPException, OSError, sqlite3.Error, ValueError):
        return None


def _still_playable(token, ticket, native):
    try:
        if not _allowed(ticket.actor) or _native(ticket.record_id) != native:
            return False
    except (OSError, sqlite3.Error, ValueError):
        return False
    with _lock:
        return _tickets.get(token) is ticket and ticket.expires > _now()


class _TicketPlayback(Response):
    """Keep file/range handling and snapshot cleanup in the ordinary recording response."""

    def __init__(self, prepared, token, ticket, native):
        super().__init__(status_code=prepared.status_code)
        self.raw_headers = prepared.raw_headers
        self.prepared = prepared
        self.token = token
        self.ticket = ticket
        self.native = native

    async def __call__(self, scope, receive, send):
        async def authorized_send(message):
            if message["type"] == "http.response.start":
                if not await asyncio.to_thread(_still_playable, self.token, self.ticket, self.native):
                    raise HTTPException(404, "Recording link unavailable or expired. Ask for Listen again.")
            await send(message)

        # Its finally block also removes the private file when authorized_send refuses.
        await self.prepared(scope, receive, authorized_send)


def playback(token, principal):
    from api import calls

    missing = HTTPException(404, "Recording link unavailable or expired. Ask for Listen again.")
    if (
        principal.kind != "user"
        or principal.on_behalf_of
        or principal.id == "recovery"
        or not principal.has("calls.content")
    ):
        raise HTTPException(403, "Sign in with your named AVA account and call content access.")
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        raise missing
    with _lock:
        ticket = _tickets.get(token)
    if not ticket or ticket.expires <= _now() or ticket.actor.on_behalf_of.id != principal.id:
        raise missing
    try:
        if not _allowed(ticket.actor):
            raise missing
        native = _native(ticket.record_id)
        if not native:
            raise missing
        response = calls._prepare_recording(*native, False, expected_identity=ticket.identity)
        response.headers["Content-Disposition"] = 'inline; filename="call.wav"'
        response.headers["Referrer-Policy"] = "no-referrer"
        return _TicketPlayback(response, token, ticket, native)
    except (HTTPException, OSError, sqlite3.Error, ValueError):
        raise missing from None
