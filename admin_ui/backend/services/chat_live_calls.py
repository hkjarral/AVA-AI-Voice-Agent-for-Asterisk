"""Live call cards: one evolving chat message per call for people on the every-call feed.

The engine pushes three moments for a call (ringing, answered, ended) off its audio
path. Core keeps them in memory only, like the live-status hub: they carry caller
identity for minutes, never land on disk, and a restart only means the final card
arrives as its own message. The bot lists due one-liners for its installation, sends
or edits them, and reports the message it wrote; the end-of-call card then edits that
same message on channels that can edit (Telegram, Slack). WhatsApp gets the final
card only unless the person chose separate messages.
"""

from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone
import re
import secrets
import threading
import time
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

PHASES = ("ringing", "answered", "ended")
_RANK = {phase: index for index, phase in enumerate(PHASES)}
EDITABLE = {"telegram", "slack"}
CALL_TTL = 4 * 3600
MAX_CALLS = 512
LIVE_PER_LINK = 3  # A burst never floods one chat; the final cards still follow the feed.
ENDED_GRACE = 90  # Seconds an ended, answered call waits for its final card to take over.
ENDED_KEEP = 900  # Caller details leave memory this long after the call ends.
TOKEN_TTL = 120
MAX_ITEMS = 32
_ID = re.compile(r"[!-~]{1,128}")
_now = time.time
_lock = threading.Lock()
_calls: "OrderedDict[str, dict]" = OrderedDict()
_sent: dict[tuple[str, str], dict] = {}
_tokens: dict[str, tuple] = {}


class Conflict(Exception):
    """The scope or item is no longer current."""


class _Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class _Scope(_Strict):
    channel: Literal["telegram", "slack", "whatsapp"]
    generation: int = Field(ge=0, le=2**31 - 1)
    installation_binding: Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]


class _List(_Scope):
    op: Literal["list"]


class _Sent(_Scope):
    op: Literal["sent"]
    item: Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
    conversation: Annotated[str, Field(pattern=r"^[!-~]{1,128}$")]
    id: Annotated[str, Field(pattern=r"^[!-~]{1,256}$")]


_OPERATION = TypeAdapter(Annotated[_List | _Sent, Field(discriminator="op")])


def key_for(call_id):
    """History keys are '<caller channel>:<conversation>'; moments use the caller channel."""
    if not isinstance(call_id, str) or not call_id:
        return None
    return call_id.split(":", 1)[0]


def _text(value, limit=64):
    return value.strip()[:limit] if isinstance(value, str) and value.strip() else None


def reset():
    with _lock:
        _calls.clear()
        _sent.clear()
        _tokens.clear()


def _prune(now):
    while _calls and (len(_calls) > MAX_CALLS or next(iter(_calls.values()))["at"] < now - CALL_TTL):
        _calls.popitem(last=False)
    for key in [key for key, call in _calls.items() if call["ended_at"] and call["ended_at"] < now - ENDED_KEEP]:
        _calls.pop(key, None)
    for pair in [pair for pair in _sent if pair[1] not in _calls]:
        _sent.pop(pair, None)
    for token in [token for token, value in _tokens.items() if value[-1] <= now]:
        _tokens.pop(token, None)


def record(moments):
    """Store the engine's pushed moments. A phase only moves forward; returns the accepted count."""
    if not isinstance(moments, list):
        return 0
    now = _now()
    accepted = 0
    with _lock:
        for moment in moments[:256]:
            if not isinstance(moment, dict):
                continue
            key, phase = key_for(moment.get("call")), moment.get("phase")
            if key is None or not _ID.fullmatch(key) or phase not in _RANK:
                continue
            call = _calls.get(key)
            if call is None:
                call = _calls[key] = {"phase": phase, "answered": False, "first": now, "ended_at": None}
            elif _RANK[phase] < _RANK[call["phase"]]:
                continue
            call["phase"] = phase
            call["at"] = now
            call["answered"] = call["answered"] or phase == "answered" or moment.get("answered") is True
            if phase == "ended" and call["ended_at"] is None:
                call["ended_at"] = now
            for field in ("caller_number", "caller_name", "called_number", "agent"):
                value = _text(moment.get(field))
                if value:
                    call[field] = value
            started = moment.get("started_at")
            if isinstance(started, str) and len(started) <= 64:
                call["started_at"] = started
            _calls.move_to_end(key)
            accepted += 1
        _prune(now)
    return accepted


def final_ref(actor, call_id):
    """The end-of-call card takes over this person's live message; no more one-liners follow."""
    key = key_for(call_id)
    if key is None:
        return None
    with _lock:
        sent = _sent.get((actor.link_id, key))
        if sent is None:
            if key in _calls:  # A late moment must not open a live message after the card.
                _sent[(actor.link_id, key)] = {"phase": "final", "final": True}
            return None
        sent["final"] = True
        if actor.channel in EDITABLE and sent.get("conversation") and sent.get("id"):
            return {"conversation": sent["conversation"], "id": sent["id"]}
    return None


def _clock(value, zone):
    try:
        stamp = datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        stamp = None
    stamp = stamp or datetime.now(timezone.utc)
    stamp = stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)
    try:
        return stamp.astimezone(ZoneInfo(zone)).strftime("%H:%M")
    except (ZoneInfoNotFoundError, ValueError, OverflowError):
        return None


def line(call, actor, fields, phase, zone):
    """One-liner for a moment, with only the person's chosen fields inside the audience ceiling."""
    from services.call_cards import NAME_PATTERN, NUMBER_PATTERN, _safe_field
    from services.chat_report_events import _has_content
    from services.viewer_projection import display_id

    content = _has_content(actor)
    source = {key: call.get(key) for key in ("caller_number", "called_number")}
    caller = []
    if content:
        for key, pattern in (("caller_name", NAME_PATTERN), ("caller_number", NUMBER_PATTERN)):
            value = _safe_field(actor, call.get(key), source, pattern) if key in fields else None
            if value:
                caller.append(value)
    who = " · ".join(caller) or "A caller"
    called = (
        _safe_field(actor, call.get("called_number"), source, NUMBER_PATTERN)
        if content and "called_number" in fields else None
    )
    agent = display_id(call.get("agent"), None) if "agent" in fields else None
    when = _clock(call.get("started_at"), zone) if "time" in fields else None
    stamp = f"{when} · " if when else ""
    if phase == "ringing":
        target = called or agent
        return f"📞 Ringing · {who}" + (f" → {target}" if target else "")
    if phase == "answered":
        return f"📞 {stamp}{who}" + (f" → {agent}" if agent else "") + " · AVA answering"
    if phase == "not_answered":
        target = called or agent
        return f"📞 {who}" + (f" → {target}" if target else "") + " · Ended before AVA answered"
    return f"📞 {stamp}{who}" + (f" → {agent}" if agent else "") + " · Call ended. See your call feed for details."


def _desired(call, now):
    if call["phase"] != "ended":
        return call["phase"]
    if not call["answered"]:
        return "not_answered"
    return "ended" if now - call["ended_at"] >= ENDED_GRACE else None


@dataclass(frozen=True)
class _Recipient:
    actor: object
    prefs: object


def _recipients(db, store, scope, now):
    from services import chat_call_feed, chat_subscriptions

    zone = chat_subscriptions._zone()
    rows = db.execute("""SELECT l.id, l.account_id FROM chat_call_feed f JOIN chat_links l ON l.id=f.link_id
        WHERE l.channel=? AND l.installation_binding=? AND f.level='every_call' AND f.announce_answered=1""", scope)
    found = []
    for link_id, owner in rows:
        actor = chat_subscriptions._principal(db, store, link_id, owner, None, *scope)
        if actor is None or actor.audience != "direct":
            continue
        prefs = chat_call_feed._settings_in(db, store, actor)
        if (prefs is None or prefs.level != "every_call" or not prefs.announce_answered
                or chat_subscriptions.quiet_now(now, zone, prefs.quiet_start, prefs.quiet_end)
                or chat_subscriptions._delivery_mode(db, actor, now) != {"mode": "text"}
                or (actor.channel not in EDITABLE and not prefs.separate_live_messages)):
            continue
        found.append(_Recipient(actor, prefs))
    return found, zone


def _list(db, store, cmd, now):
    with _lock:
        _prune(now)
        if not _calls:  # The bot asks every few seconds; skip the recipient query when nothing is live.
            return {"items": []}
    recipients, zone = _recipients(db, store, (cmd.channel, cmd.installation_binding), now)
    items = []
    with _lock:
        _prune(now)
        calls = list(_calls.items())
        for person in recipients:
            link = person.actor.link_id
            active = sum(1 for (owner, key), sent in _sent.items()
                         if owner == link and not sent.get("final") and key in _calls
                         and _calls[key]["phase"] != "ended")
            for key, call in calls:
                if len(items) >= MAX_ITEMS:
                    break
                sent = _sent.get((link, key))
                if call["first"] < person.prefs.started_at or (sent and sent.get("final")):
                    continue
                phase = _desired(call, now)
                if phase is None or (sent and sent["phase"] == phase):
                    continue
                if sent is None and (phase not in ("ringing", "answered") or active >= LIVE_PER_LINK):
                    continue  # Never open with an end; never exceed the per-chat live limit.
                editable = cmd.channel in EDITABLE
                if not editable and phase not in ("ringing", "answered"):
                    continue  # WhatsApp separate messages stop at answered; the final card follows.
                token = secrets.token_hex(16)
                _tokens[token] = (link, key, phase, cmd.channel, cmd.installation_binding, now + TOKEN_TTL)
                item = {"item": token, "destination": person.actor.external_id, "destination_kind": "direct",
                        "text": line(call, person.actor, person.prefs.card_fields, phase, zone)}
                if editable and sent and sent.get("conversation") and sent.get("id"):
                    item["replace"] = {"conversation": sent["conversation"], "id": sent["id"]}
                # One attempt per phase: an unreported send is never repeated.
                _sent[(link, key)] = {**(sent or {}), "phase": phase}
                if sent is None:
                    active += 1
                items.append(item)
    return {"items": items}


def _report(cmd, now):
    with _lock:
        entry = _tokens.pop(cmd.item, None)
        if entry is None or entry[-1] <= now or entry[3:5] != (cmd.channel, cmd.installation_binding):
            raise Conflict()
        link, key, phase = entry[:3]
        sent = _sent.get((link, key))
        if sent is None or sent.get("final"):
            return {"state": "superseded"}
        sent.update(conversation=cmd.conversation, id=cmd.id)
    return {"state": "sent"}


def exchange(payload):
    """The bot's live-card lane: list due one-liners for this installation, then report each write."""
    from services import chat_links

    cmd = _OPERATION.validate_python(payload)
    now = int(_now())
    store = chat_links._store()
    with store.transaction() as db:
        if not chat_links.active(db, cmd.channel, generation=cmd.generation,
                                 installation_binding=cmd.installation_binding):
            raise Conflict()
        if cmd.op == "list":
            return _list(db, store, cmd, now)
    return _report(cmd, now)
