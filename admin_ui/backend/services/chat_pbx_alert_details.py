"""Recipient-bound read-only registration and configured-route follow-ups.

No model tools, arbitrary identifiers, caller lookup, config mutation or actions.
"""

import asyncio
from contextlib import closing
import hashlib
import hmac
import json
import re
import sqlite3
import time
import threading
from concurrent.futures import Future
from services import call_feed_actions as feed, chat_authority, chat_links
from services import chat_alert_sources as sources, chat_operator_notices as notices
from services import chat_alert_settings, pbx_commands, pbx_registration_monitor
from services.pbx_state import PBXStateClient
from services.viewer_projection import display_id

_clock = time.time
_route_io = threading.BoundedSemaphore(1)
KINDS = ("phone_line_down", "extension_offline")
UNAVAILABLE = "These alert details are no longer available or current evidence could not be verified. Open AVA privately to check current PBX and agent configuration."


def allowed(actor):
    return notices.recipient(actor) and chat_authority.current(actor)


def reference(actor, proof):
    return hashlib.sha256(
        "\0".join(
            (
                actor.link_id,
                feed._scope(actor),
                proof["source_id"],
                str(proof["seq"]),
                proof["anchor"],
                "pbx_alert_details",
            )
        ).encode()
    ).hexdigest()[:32]


def source(proof, now):
    try:
        if proof.get("alert_kind") not in KINDS or proof.get("phase") != "opened":
            return None
        with notices._source_reader() as db:
            if db is None or notices._source(db)[0] != proof["source_id"]:
                return None
            row = db.execute(
                "SELECT t.alert_id,t.phase,a.subject FROM chat_alert_transitions t JOIN alerts a ON a.id=t.alert_id WHERE t.seq=? AND t.phase='opened' AND a.kind=? AND a.state IN ('open','acknowledged') AND t.at<=? AND t.at>?",
                (proof["seq"], proof["alert_kind"], now, now - 7 * 86400),
            ).fetchone()
            key = db.execute(
                "SELECT value FROM chat_alert_meta WHERE name='private_key'"
            ).fetchone()
            if (
                row is None
                or notices._anchor(row) != proof["anchor"]
                or key is None
                or not isinstance(key[0], bytes)
                or len(key[0]) != 32
            ):
                return None
            prefix = (
                "trunk" if proof["alert_kind"] == "phone_line_down" else "extension"
            )
            if not re.fullmatch(prefix + r":[a-p]{64}", row["subject"]):
                return None
            return row["subject"], key[0]
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
        return None


def current_in(db, actor, token):
    store = chat_links._store()
    if not notices.recipient(actor) or not chat_authority.current_in(db, store, actor):
        return None
    for kind in KINDS:
        if not notices.enabled(db, kind):
            continue
        row = db.execute(
            "SELECT source_id,seq,anchor,muted FROM chat_operator_notice_cursor WHERE link_id=? AND kind=?",
            (actor.link_id, kind),
        ).fetchone()
        if not row or row["muted"] or not row["source_id"] or not row["anchor"]:
            continue
        proof = dict(row)
        proof.update(alert_kind=kind, phase="opened")
        if hmac.compare_digest(reference(actor, proof), token) and source(
            proof, _clock()
        ):
            return proof
    return None


def current(actor, token):
    if not notices.recipient(actor):
        return None
    with chat_links._store().transaction() as db:
        return current_in(db, actor, token)


def button(actor, proof):
    return feed.button(
        "pbx_alert_details",
        (
            "Line status and next steps"
            if proof["alert_kind"] == "phone_line_down"
            else "Affected agent routes"
        ),
        reference(actor, proof),
    )


def command(actor, proof):
    return (
        ("pbxdetails" if actor.channel == "slack" else "/pbxdetails")
        + " "
        + reference(actor, proof)
    )


def card(actor, proof, text):
    if not notices.recipient(actor) or source(proof, _clock()) is None:
        return None
    return {
        "kind": "operator_alert",
        "fields": [["PBX alert", text]],
        "buttons": [button(actor, proof)],
    }


def roster():
    from services.agent_writes import _agent_reader

    with _agent_reader() as db:
        if db is None:
            return None
        rows = db.execute(
            "SELECT slug,tools_json,tool_configs_json FROM agents WHERE is_active=1 ORDER BY slug LIMIT 501"
        ).fetchall()
    return [dict(row) for row in rows] if len(rows) <= 500 else None


def routes(endpoint, actor=None):
    """Exact effective per-agent transfer inventories; never infer failed calls."""
    from src.tools.runtime_config import resolve_agent_tool_config

    agents = roster()
    if agents is None or len(agents) > 500:
        return None
    cfg = sources._config()
    matched = []
    for agent in agents:
        selected = json.loads(agent["tools_json"] or "[]")
        if not isinstance(selected, list):
            return None
        if not {
            "blind_transfer",
            "attended_transfer",
            "live_agent_transfer",
        }.intersection(selected):
            continue
        if (
            len(agent["tools_json"] or "") > 16384
            or len(agent["tool_configs_json"] or "") > 65536
        ):
            return None
        effective = resolve_agent_tool_config(cfg, agent["tool_configs_json"]).config
        transfer = (effective.get("tools") or {}).get("transfer") or {}
        if transfer.get("enabled") is False:
            continue
        technology = transfer.get("technology", "PJSIP")
        destinations = transfer.get("destinations") or {}
        internal = ((effective.get("tools") or {}).get("extensions") or {}).get(
            "internal"
        ) or {}
        if (
            not isinstance(destinations, dict)
            or not isinstance(internal, dict)
            or len(destinations) > 500
            or len(internal) > 500
        ):
            return None
        candidates = []
        if {"blind_transfer", "attended_transfer"}.intersection(selected):
            candidates += [
                (d.get("target"), d)
                for d in destinations.values()
                if isinstance(d, dict) and d.get("type") == "extension"
            ]
        if "live_agent_transfer" in selected:
            override = transfer.get("live_agent_destination_key")
            if override and isinstance(destinations.get(override), dict):
                d = destinations[override]
                if d.get("type") == "extension":
                    candidates.append((d.get("target"), d))
            else:
                candidates += [
                    (str(k), d)
                    for k, d in internal.items()
                    if isinstance(d, dict) and d.get("transfer") is not False
                ]
                # Legacy fallback may select a uniquely marked transfer destination.
                legacy = [
                    d
                    for k, d in destinations.items()
                    if isinstance(d, dict)
                    and (d.get("live_agent") is True or k == "live_agent")
                ]
                if len(legacy) == 1 and legacy[0].get("type") == "extension":
                    candidates.append((legacy[0].get("target"), legacy[0]))
        for target, destination in candidates:
            if not isinstance(target, str) or not re.fullmatch(r"[0-9]{1,6}", target):
                continue
            config = (
                destination
                if destination.get("dial_string")
                else internal.get(target, {})
            )
            if not isinstance(config, dict):
                return None
            explicit = config.get("dial_string") or config.get("device_state_id")
            tech = config.get("device_state_tech")
            inferred = (tech if tech and tech != "auto" else technology) + "/" + target
            if explicit:
                if not re.fullmatch(r"(PJSIP|SIP)/" + re.escape(target), str(explicit)):
                    if endpoint.endswith("/" + target):
                        return None
                    continue
                inferred = explicit
            if inferred == endpoint:
                matched.append(display_id(agent["slug"], "[redacted agent identifier]"))
                break
    if actor is not None:
        from assistant.redaction import redact_for

        matched = [redact_for(actor, name, source=cfg) for name in matched]
    return tuple(sorted(matched))


async def bounded_routes(endpoint, actor):
    # A cancelled HTTP request cannot accumulate background configuration reads.
    if not _route_io.acquire(blocking=False):
        return None
    future = Future()

    def worker():
        try:
            if future.set_running_or_notify_cancel():
                future.set_result(routes(endpoint, actor))
        except Exception:
            if not future.done():
                future.set_result(None)
        finally:
            _route_io.release()

    try:
        threading.Thread(target=worker, daemon=True, name="pbx-alert-routes").start()
    except Exception:
        _route_io.release()
        return None
    try:
        return await asyncio.wait_for(asyncio.wrap_future(future), 3)
    except TimeoutError:
        return None


def line_text(status):
    if status not in {"registered", "rejected", "unregistered", "stopped"}:
        return None
    return (
        "Current registration state: "
        + status
        + ". This registration evidence does not establish whether calls were missed. "
        "Open Asterisk privately and check the configured registration and provider credentials, then the PBX/provider connection. "
        "Rejected can indicate credentials or provider policy; unregistered or stopped can be intentional. No setup change has been made."
    )


def cached_registrations(now):
    with notices._source_reader() as db:
        if db is None:
            return None
        row = db.execute("SELECT sample FROM registration_poll WHERE id=1").fetchone()
    sample = (
        pbx_commands.RegistrationObservation.model_validate_json(row[0])
        if row and row[0]
        else None
    )
    return (
        sample
        if sample
        and sample.coverage == "known"
        and now - pbx_registration_monitor.MAX_AGE <= sample.observed_at <= now
        else None
    )


async def _evidence(actor, proof):
    if not await asyncio.to_thread(allowed, actor):
        return None
    origin = await asyncio.to_thread(source, proof, _clock())
    if origin is None:
        return None
    subject, key = origin
    try:
        async with asyncio.timeout(4):
            policy = await asyncio.to_thread(chat_alert_settings.read)
            if not policy["enabled"].get(proof["alert_kind"]):
                return None
            if proof["alert_kind"] == "phone_line_down":
                if not pbx_commands.registration_reads_enabled():
                    return None
                try:
                    sample = await asyncio.to_thread(cached_registrations, _clock())
                except (sqlite3.Error, OSError, ValueError):
                    sample = None
                if sample is None:
                    sample = await pbx_commands.read_registrations(actor.on_behalf_of)
                if (
                    sample.coverage != "known"
                    or not _clock() - 75 <= sample.observed_at <= _clock() + 2
                ):
                    return None
                rows = [
                    r
                    for r in sample.registrations
                    if hmac.compare_digest(
                        sources.reference(key, "trunk", r.registration_id), subject
                    )
                ]
                if len(rows) != 1:
                    return None
                text = line_text(rows[0].status)
                binding = ("line", rows[0].registration_id, rows[0].status)
            else:
                selected = [
                    s
                    for s in policy["selected_extensions"]
                    if hmac.compare_digest(
                        sources.reference(key, "extension", s), subject
                    )
                ]
                if len(selected) != 1:
                    return None
                endpoint = selected[0]
                sample = await PBXStateClient().read()
                if (
                    sample.coverage.state != "known"
                    or sample.observed_at is None
                    or not _clock() - 5 <= sample.observed_at <= _clock() + 2
                ):
                    return None
                rows = [
                    e
                    for e in sample.endpoints
                    if e.technology + "/" + e.resource == endpoint
                ]
                if len(rows) != 1 or rows[0].state != "offline":
                    return None
                agents = await bounded_routes(endpoint, actor)
                if not agents or len(agents) > 50:
                    return None
                text = (
                    "Current active agents with effective transfer routes to this still-selected offline endpoint: "
                    + ", ".join(agents)
                    + ". "
                    "This is a configuration risk, not evidence that any transfer or call failed. PBX dialplan routing and actual call outcomes are not established by this configuration reference. Open Agents privately to review the selected destinations and Asterisk to check endpoint connectivity. No setup change has been made."
                )
                binding = ("extension", endpoint, agents)
            if (
                text
                and await asyncio.to_thread(allowed, actor)
                and await asyncio.to_thread(source, proof, _clock())
            ):
                return (
                    text,
                    hashlib.sha256(
                        json.dumps(binding, separators=(",", ":")).encode()
                    ).hexdigest(),
                )
    except Exception:
        return None
    return None


def disclosed(actor, token):
    store = chat_links._store()
    with store.transaction() as db:
        return bool(
            chat_authority.current_in(db, store, actor)
            and db.execute(
                "SELECT 1 FROM call_feed_reply_guards WHERE scope=? AND mode=? AND expires>?",
                (feed._scope(actor), "pbx_alert_details:ready:" + token, _clock()),
            ).fetchone()
        )


def is_command(text):
    return text.strip().lower().removeprefix("/").split(maxsplit=1)[:1] == [
        "pbxdetails"
    ]


async def dispatch(actor, text, *, supported=()):
    match = re.fullmatch(r"/?pbxdetails ([0-9a-f]{32})", text.strip(), re.I)
    proof = await asyncio.to_thread(current, actor, match[1]) if match else None
    if proof is None:
        return feed.Reply({"kind": "text", "text": UNAVAILABLE})
    token = match[1]
    if proof["alert_kind"] == "extension_offline" and not await asyncio.to_thread(
        disclosed, actor, token
    ):
        warning = (
            feed.CHANNEL[actor.channel]
            + " can store agent routing identifiers shared here. Open Agents privately, or request these details again after reading this notice to share redacted routing identifiers in this direct chat. No caller identity or call content is included."
        )
        body = {
            "kind": "text",
            "text": warning + " Send " + command(actor, proof) + ".",
        }
        if "pbx_alert_details" in supported:
            body = {
                "kind": "card",
                "card": {
                    "kind": "feed_disclosure",
                    "fields": [["Sharing routing details", warning]],
                    "buttons": [button(actor, proof)],
                },
            }
        return feed.Reply(body, "pbx_alert_details:notice:" + token)
    result = await evidence(actor, proof)
    if result is None:
        return feed.Reply({"kind": "text", "text": UNAVAILABLE})
    value, digest = result
    return feed.Reply(
        {"kind": "text", "text": value},
        f"pbx_alert_details:content:{token}:{digest}:{int(_clock()*1000)}",
    )


def check_delivery(db, actor, mode, stamp, *, delivered):
    match = re.fullmatch(
        r"pbx_alert_details:(notice|content):([0-9a-f]{32})(?::[0-9a-f]{64}:[0-9]{1,16})?",
        mode,
    )
    if (
        not match
        or not notices.recipient(actor)
        or not chat_authority.current_in(db, chat_links._store(), actor)
    ):
        return False
    # Current cursor/selection, not merely the existence of a historical alert.
    proof = current_in(db, actor, match[2])
    if proof is None:
        return False
    if delivered and match[1] == "notice":
        db.execute(
            "UPDATE call_feed_reply_guards SET mode=?,expires=? WHERE scope=? AND mode=?",
            (
                "pbx_alert_details:ready:" + match[2],
                stamp + 600,
                feed._scope(actor),
                mode,
            ),
        )
    return True


def pending_guard(actor, room, receipt):
    digest = hashlib.sha256(receipt.encode()).hexdigest()
    with closing(chat_links._store()._connect()) as db:
        row = db.execute(
            """SELECT g.scope,g.mode FROM call_feed_reply_guards g JOIN bot_exchange_receipts r ON r.receipt=g.receipt
            WHERE r.receipt=? AND r.account_id=? AND r.link_id=? AND r.channel=? AND r.conversation=?
            AND r.installation_binding=? AND r.generation=? AND r.audience=? AND r.account_version=?
            AND r.expires_at>? AND r.admitted=0 AND g.expires>?""",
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
                _clock(),
            ),
        ).fetchone()
    if row and row["mode"].startswith("pbx_alert_details:content:"):
        return digest, row["scope"], row["mode"]
    return None


async def _validate_pending(actor, room, receipt):
    from services.chat_wait_details import DeliveryValidation

    try:
        pending = await asyncio.to_thread(pending_guard, actor, room, receipt)
        if pending is None:
            return None
        digest, scope, mode = pending
        match = re.fullmatch(
            r"pbx_alert_details:content:([0-9a-f]{32}):([0-9a-f]{64}):([0-9]{1,16})",
            mode,
        )
        confirmed = False
        async with asyncio.timeout(4):
            if (
                match
                and scope == feed._scope(actor)
                and _clock() - 15 <= int(match[3]) / 1000 <= _clock() + 2
            ):
                proof = await asyncio.to_thread(current, actor, match[1])
                if proof is not None and (
                    proof["alert_kind"] == "phone_line_down"
                    or await asyncio.to_thread(disclosed, actor, match[1])
                ):
                    result = await evidence(actor, proof)
                    confirmed = bool(
                        result and hmac.compare_digest(result[1], match[2])
                    )
        return DeliveryValidation(digest, scope, mode, time.monotonic(), confirmed)
    except Exception:
        return None


def admit_validation_in(db, actor, digest, validation):
    from services.chat_wait_details import DeliveryValidation

    row = db.execute(
        "SELECT scope,mode FROM call_feed_reply_guards WHERE receipt=?", (digest,)
    ).fetchone()
    if row is None or not row["mode"].startswith("pbx_alert_details:content:"):
        return True
    return (
        isinstance(validation, DeliveryValidation)
        and validation.confirmed
        and validation.receipt_digest == digest
        and validation.scope == row["scope"] == feed._scope(actor)
        and validation.mode == row["mode"]
        and 0 <= time.monotonic() - validation.checked_at <= 2
    )


async def evidence(actor, proof):
    try:
        async with asyncio.timeout(4):
            return await _evidence(actor, proof)
    except Exception:
        return None


async def validate_pending(actor, room, receipt):
    try:
        async with asyncio.timeout(4):
            return await _validate_pending(actor, room, receipt)
    except Exception:
        return None
