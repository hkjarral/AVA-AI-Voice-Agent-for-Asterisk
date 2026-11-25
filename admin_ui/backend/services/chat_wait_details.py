"""Ephemeral, recipient-bound current wait details using Stage3 disclosure.

No identity cache or model tool. Chat accepts only opaque per-recipient alert
references, never engine wait subjects, channel IDs or arbitrary call lookups.
"""

import asyncio
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import json
import math
import re
import sqlite3
import time
import httpx
from services import call_cards, call_feed_actions, chat_authority, chat_links
from services import chat_operator_notices as notices
from services.chat_alert_facts import WAIT_REASONS
from services.engine_pairing import signed_json_request
from services.pairing_checks import model_loopback_targets
from services.pbx_state import PBXStateClient

PATH = "/pbx/wait-details"
_clock = time.time
UNAVAILABLE = "Current caller identity could not be verified. The generic wait reason and duration remain the only evidence; the call or transfer may have changed. Queue caller identity is not available from this correlation."


class PrivateText(str):
    def __new__(cls, text, observed_at, binding_digest=None):
        value = super().__new__(cls, text)
        value.observed_at = observed_at
        value.binding_digest = binding_digest
        return value


def disclosed_in(db, actor):
    return bool(
        db.execute(
            "SELECT 1 FROM call_feed_disclosures WHERE link_id=? AND scope=?",
            (actor.link_id, call_feed_actions._scope(actor)),
        ).fetchone()
    )


def card(actor, proof, text):
    if (proof.get("facts") or {}).get("reason") == "queue":
        return None
    if not actor.has("calls.content") or _source_subject(proof, _clock()) is None:
        return None
    return {
        "kind": "operator_alert",
        "fields": [["Caller waiting", text]],
        "buttons": [button(actor, proof)],
    }


def allowed(actor):
    return (
        notices.recipient(actor)
        and actor.has("calls.content")
        and chat_authority.current(actor)
    )


def reference(actor, proof):
    fields = (
        actor.link_id,
        call_feed_actions._scope(actor),
        proof["source_id"],
        str(proof["seq"]),
        proof["anchor"],
        "wait_details",
    )
    return hashlib.sha256("\0".join(fields).encode()).hexdigest()[:32]


def command(actor, proof):
    prefix = "waitdetails" if actor.channel == "slack" else "/waitdetails"
    return prefix + " " + reference(actor, proof)


def button(actor, proof):
    return call_feed_actions.button(
        "wait_details", "View caller wait details", reference(actor, proof)
    )


def _source_subject(proof, now):
    try:
        if (
            proof.get("alert_kind") != "caller_waiting"
            or proof.get("phase") != "opened"
        ):
            return None
        with notices._source_reader() as db:
            if db is None or notices._source(db)[0] != proof["source_id"]:
                return None
            row = db.execute(
                "SELECT t.alert_id,t.phase,a.subject FROM chat_alert_transitions t JOIN alerts a ON a.id=t.alert_id WHERE t.seq=? AND t.phase='opened' AND a.kind='caller_waiting' AND a.state IN ('open','acknowledged') AND t.at<=? AND t.at>?",
                (proof["seq"], now, now - 7 * 86400),
            ).fetchone()
            key = db.execute(
                "SELECT value FROM chat_alert_meta WHERE name='private_key'"
            ).fetchone()
            if (
                row is None
                or notices._anchor(row) != proof["anchor"]
                or not re.fullmatch(r"wait:[a-p]{64}", row["subject"])
                or key is None
                or not isinstance(key[0], bytes)
                or len(key[0]) != 32
            ):
                return None
            return row["subject"], key[0]
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
        return None


async def _engine_subject(subject, key):
    from services.chat_alert_sources import reference as source_reference

    sample = await PBXStateClient().read()
    if (
        sample.coverage.state != "known"
        or sample.observed_at is None
        or not _clock() - 5 <= sample.observed_at <= _clock() + 2
    ):
        return None
    matches = [
        w.subject
        for w in sample.waiters
        if w.state == "known"
        and w.reason != "ended"
        and hmac.compare_digest(source_reference(key, "wait", w.subject), subject)
    ]
    return matches[0] if len(matches) == 1 else None


async def _private_read(subject):
    if not isinstance(subject, str) or not re.fullmatch(r"wait:[a-p]{64}", subject):
        return None
    try:
        async with asyncio.timeout(3):
            targets = await asyncio.to_thread(model_loopback_targets, PATH)
            if not targets:
                return None
            raw, headers = await asyncio.to_thread(
                signed_json_request, "POST", targets[0], {"subject": subject}
            )
            async with httpx.AsyncClient(
                trust_env=False,
                follow_redirects=False,
                timeout=httpx.Timeout(2.5, connect=0.5),
            ) as client:
                async with client.stream(
                    "POST",
                    targets[0],
                    content=raw,
                    headers={**headers, "Accept-Encoding": "identity"},
                ) as response:
                    if (
                        response.status_code != 200
                        or response.headers.get("Content-Encoding", "identity")
                        != "identity"
                    ):
                        return None
                    body = bytearray()
                    async for chunk in response.aiter_raw(chunk_size=4096):
                        if len(body) + len(chunk) > 4096:
                            return None
                        body.extend(chunk)
                    return json.loads(body)
    except Exception:
        return None


def _format(raw):
    if type(raw) is not dict or set(raw) != {
        "schema_version",
        "observed_at",
        "state",
        "reason",
        "wait_seconds",
        "caller",
        "ownership",
    }:
        return None
    stamp = raw["observed_at"]
    seconds = raw["wait_seconds"]
    reason = raw["reason"]
    caller = raw["caller"]
    if (
        type(raw["schema_version"]) is not int
        or raw["schema_version"] != 1
        or type(stamp) not in (int, float)
        or not 0 <= stamp <= 2**53 - 1
        or not math.isfinite(stamp)
        or not _clock() - 5 <= stamp <= _clock() + 2
        or raw["state"] != "known"
        or not isinstance(raw["ownership"], str)
        or re.fullmatch(r"[0-9a-f]{64}", raw["ownership"]) is None
        or type(reason) is not str
        or reason not in WAIT_REASONS
        or reason == "queue"
    ):
        return None
    timed = reason in {"ringing", "awaiting_handoff", "awaiting_acceptance"}
    if (
        timed
        and (
            type(seconds) not in (int, float)
            or not 0 <= seconds <= 604800
            or not math.isfinite(seconds)
        )
        or not timed
        and seconds is not None
    ):
        return None
    if (
        type(caller) is not dict
        or set(caller) != {"name", "number"}
        or any(
            value is not None and (type(value) is not str or len(value) > 128)
            for value in caller.values()
        )
    ):
        return None
    return reason, seconds, caller, raw["ownership"]


async def private_text(actor, proof):
    if not await asyncio.to_thread(allowed, actor) or not await asyncio.to_thread(
        call_feed_actions._disclosed, actor
    ):
        return None
    source = await asyncio.to_thread(_source_subject, proof, _clock())
    if source is None:
        return None
    subject = await _engine_subject(*source)
    if subject is None:
        return None
    raw = await _private_read(subject)
    checked = _format(raw)
    if (
        checked is None
        or not await asyncio.to_thread(allowed, actor)
        or not await asyncio.to_thread(call_feed_actions._disclosed, actor)
    ):
        return None
    reason, seconds, caller, ownership = checked
    source_fields = {"caller_number": caller["number"]}
    name = call_cards._safe_field(
        actor, caller["name"], source_fields, r"[^\W\d_](?:[^\W\d_]|[ .’'-]){0,63}"
    )
    number = call_cards._safe_field(
        actor, caller["number"], source_fields, r"\+?[0-9][0-9 ()-]{0,30}"
    )
    who = " · ".join(value for value in (name, number) if value)
    why = (
        WAIT_REASONS[reason]
        + (
            f" for {int(seconds)} seconds"
            if seconds is not None
            else ". A continuous duration is not established"
        )
        + "."
    )
    text = (
        ("Caller ID: " + who + ". " if who else "Caller identity is unavailable. ")
        + why
        + " Checked against the current AVA-owned call and transfer/request; caller ID is not verified identity."
    )
    checked_at = datetime.fromtimestamp(raw["observed_at"], timezone.utc).strftime(
        "%Y-%m-%d %H:%M:%S UTC"
    )
    text = "Checked at " + checked_at + ". " + text
    binding = hashlib.sha256(
        json.dumps([subject, ownership, reason, who], separators=(",", ":")).encode()
    ).hexdigest()
    return PrivateText(text, raw["observed_at"], binding)


def _current_proof(actor, token):
    if not allowed(actor):
        return None
    store = chat_links._store()
    with store.transaction() as db:
        if not chat_authority.current_in(db, store, actor) or not notices.enabled(
            db, "caller_waiting"
        ):
            return None
        row = db.execute(
            "SELECT source_id,seq,anchor,muted FROM chat_operator_notice_cursor WHERE link_id=? AND kind='caller_waiting'",
            (actor.link_id,),
        ).fetchone()
        if not row or row["muted"] or not row["source_id"] or not row["anchor"]:
            return None
        proof = {
            "source_id": row["source_id"],
            "seq": row["seq"],
            "anchor": row["anchor"],
            "alert_kind": "caller_waiting",
            "phase": "opened",
        }
        if not hmac.compare_digest(reference(actor, proof), token):
            return None
        return proof if _source_subject(proof, _clock()) else None


def is_command(text):
    return text.strip().lower().removeprefix("/").split(maxsplit=1)[:1] == [
        "waitdetails"
    ]


async def dispatch(actor, text, *, supported=()):
    match = re.fullmatch(r"/?waitdetails ([0-9a-f]{32})", text.strip(), re.IGNORECASE)
    proof = await asyncio.to_thread(_current_proof, actor, match[1]) if match else None
    if proof is None:
        return call_feed_actions.Reply({"kind": "text", "text": UNAVAILABLE})
    recorded = await asyncio.to_thread(recorded_text, proof)
    if not await asyncio.to_thread(call_feed_actions._disclosed, actor):
        message = f"{call_feed_actions.CHANNEL[actor.channel]} can store caller identity and call content sent here. View details only in your own direct chat, or use AVA privately. No caller identity is included in this notice."
        body = {
            "kind": "card",
            "card": {
                "kind": "feed_disclosure",
                "fields": [["Sharing caller details", message]],
                "buttons": [
                    call_feed_actions.button(
                        "wait_details", "Share details in this chat", match[1]
                    )
                ],
            },
        }
        if "wait_details" not in supported:
            hint = command(actor, proof)
            return call_feed_actions.Reply(
                {
                    "kind": "text",
                    "text": message
                    + " To share details after reading this notice, send "
                    + hint
                    + ".",
                },
                "notice",
            )
        return call_feed_actions.Reply(body, "notice")
    text = await private_text(actor, proof)
    if not isinstance(text, PrivateText) or not text.binding_digest:
        text = None
    return call_feed_actions.Reply(
        {"kind": "text", "text": text or recorded + UNAVAILABLE},
        (
            f"wait_details:{match[1]}:{text.binding_digest}:{int(text.observed_at*1000)}"
            if isinstance(text, PrivateText) and text.binding_digest
            else None
        ),
    )


def recorded_text(proof):
    """Only already-approved fixed reason/duration facts, never caller lookup."""
    from services import chat_alert_facts

    try:
        with notices._source_reader() as db:
            if db is None or notices._source(db)[0] != proof.get("source_id"):
                return ""
            row = db.execute(
                "SELECT alert_id,phase,CASE WHEN length(facts)<=256 THEN facts END AS facts FROM chat_alert_transitions WHERE seq=?",
                (proof.get("seq"),),
            ).fetchone()
            if row is None or notices._anchor(row) != proof.get("anchor"):
                return ""
            facts = chat_alert_facts.read(row["facts"], "caller_waiting", "opened")
            text = chat_alert_facts.describe(facts, "caller_waiting", "opened")
            return "Recorded notice: " + text if text else ""
    except (OSError, ValueError, TypeError, sqlite3.Error):
        return ""


@dataclass(frozen=True)
class DeliveryValidation:
    receipt_digest: str
    scope: str
    mode: str
    checked_at: float
    confirmed: bool


def _pending_guard(actor, room, receipt):
    """Read a recipient/room-bound guard; close it before any remote operation."""
    digest = hashlib.sha256(receipt.encode()).hexdigest()
    store = chat_links._store()
    with closing(store._connect()) as db:
        row = db.execute(
            """SELECT g.scope,g.mode FROM call_feed_reply_guards g JOIN bot_exchange_receipts r ON r.receipt=g.receipt
            WHERE r.receipt=? AND r.account_id=? AND r.link_id=? AND r.channel=? AND r.conversation=?
            AND r.installation_binding=? AND r.generation=? AND r.audience=? AND r.account_version=?
            AND r.expires_at>? AND r.admitted=0""",
            (
                digest,
                actor.on_behalf_of.id,
                actor.link_id,
                actor.channel,
                room,
                actor.installation_binding,
                actor.generation,
                actor.audience,
                actor.account_version,
                int(_clock()),
            ),
        ).fetchone()
    if not row or not row["mode"].startswith("wait_details:"):
        return None
    return digest, row["scope"], row["mode"]


async def _validate_pending(actor, room, receipt):
    """Refresh ownership before the native send check; never hold a write txn."""
    try:
        pending = await asyncio.to_thread(_pending_guard, actor, room, receipt)
        if pending is None:
            return None
        digest, scope, mode = pending
        match = re.fullmatch(
            r"wait_details:([0-9a-f]{32}):([0-9a-f]{64}):([0-9]{1,16})", mode
        )
        confirmed = False
        async with asyncio.timeout(4):
            if (
                match
                and scope == call_feed_actions._scope(actor)
                and _clock() - 15 <= int(match[3]) / 1000 <= _clock() + 2
            ):
                proof = await asyncio.to_thread(_current_proof, actor, match[1])
                fresh = await private_text(actor, proof) if proof is not None else None
                confirmed = (
                    isinstance(fresh, PrivateText)
                    and fresh.binding_digest is not None
                    and _clock() - 5 <= fresh.observed_at <= _clock() + 2
                    and hmac.compare_digest(fresh.binding_digest, match[2])
                )
        return DeliveryValidation(digest, scope, mode, time.monotonic(), confirmed)
    except Exception:
        # Missing, stale, changed or timed-out evidence cannot admit wait content.
        return None


def admit_validation_in(db, actor, digest, validation):
    """Only trusted in-process evidence may authorize this exact guarded receipt."""
    row = db.execute(
        "SELECT scope,mode FROM call_feed_reply_guards WHERE receipt=?", (digest,)
    ).fetchone()
    if row is None or not row["mode"].startswith("wait_details:"):
        return True
    return (
        isinstance(validation, DeliveryValidation)
        and validation.confirmed
        and validation.receipt_digest == digest
        and validation.scope == row["scope"] == call_feed_actions._scope(actor)
        and validation.mode == row["mode"]
        and 0 <= time.monotonic() - validation.checked_at <= 2
    )


async def validate_pending(actor, room, receipt):
    """The whole read/revalidation, including local waits, has a four-second cap."""
    try:
        async with asyncio.timeout(4):
            return await _validate_pending(actor, room, receipt)
    except Exception:
        return None
