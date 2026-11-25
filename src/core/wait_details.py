"""Authenticated, ephemeral identity projection for an exact current AVA wait.

No ARI/network work, persistence, logging, raw channel identifiers or history.
"""

import asyncio
import json
import hashlib
import hmac
import re
from aiohttp import web

SUBJECT = re.compile(r"wait:[a-p]{64}")


def unknown(wall):
    return {
        "schema_version": 1,
        "observed_at": wall,
        "state": "unknown",
        "reason": "unknown",
        "wait_seconds": None,
        "caller": None,
        "ownership": None,
    }


def _text(value, limit):
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= limit
        or any(ord(c) < 32 or ord(c) == 127 for c in value)
    ):
        return None
    return value.strip() or None


def project(sessions, monitor, subject, *, now, wall, owners, known):
    result = unknown(wall)
    if (
        not SUBJECT.fullmatch(subject)
        or sessions is None
        or len(sessions) > 500
        or not known
    ):
        return result
    rows = monitor.project(sessions, leg_owners=owners, now=now, known=known)
    row = next(
        (
            r
            for r in rows
            if r["subject"] == subject
            and r["state"] == "known"
            and r["reason"] != "ended"
        ),
        None,
    )
    binding = monitor.lookup(subject, sessions, now=now) if row else None
    if binding is None:
        return result
    matches = [
        s
        for s in sessions
        if s.call_id == binding["call_id"]
        and s.history_record_id == binding["record_id"]
        and s.caller_channel_id == binding["caller_channel_id"]
    ]
    if len(matches) != 1:
        return result
    owner = matches[0]
    number = _text(owner.caller_number, 32)
    if number is not None and not re.fullmatch(r"\+?[0-9 ()-]{1,32}", number):
        number = None
    identity = [
        subject,
        str(id(owner)),
        owner.history_record_id,
        owner.context_name,
        owner.provider_name,
        owner.routing_method,
        owner.called_number,
    ]
    if any(
        value is not None and (not isinstance(value, str) or len(value) > 256)
        for value in identity
    ):
        return result
    ownership = hmac.new(
        monitor.key,
        json.dumps(identity, separators=(",", ":")).encode(),
        hashlib.sha256,
    ).hexdigest()
    return {
        **result,
        "ownership": ownership,
        "state": "known",
        "reason": row["reason"],
        "wait_seconds": row["wait_seconds"],
        "caller": {"name": _text(owner.caller_name, 128), "number": number},
    }


async def details(store, monitor, subject, **evidence):
    return await store.pbx_wait_details(monitor, subject, **evidence)


class WaitDetails:
    async def handle(self, engine, request, body):
        if (
            request.method != "POST"
            or request.raw_path != "/pbx/wait-details"
            or len(body) > 256
        ):
            return web.json_response({"error": "invalid_request"}, status=400)
        try:

            def unique(items):
                result = dict(items)
                if len(result) != len(items):
                    raise ValueError()
                return result

            data = json.loads(body, object_pairs_hook=unique)
            if (
                type(data) is not dict
                or set(data) != {"subject"}
                or not isinstance(data["subject"], str)
                or not SUBJECT.fullmatch(data["subject"])
            ):
                raise ValueError()
        except (ValueError, UnicodeError):
            return web.json_response({"error": "invalid_request"}, status=400)
        observation = engine.pbx_observation
        wall = observation.wall()

        def snapshot():
            return evidence_snapshot(engine)

        try:
            async with asyncio.timeout(1):
                result = await details(
                    engine.session_store,
                    observation.wait_monitor,
                    data["subject"],
                    evidence_snapshot=snapshot,
                )
        except Exception:
            result = unknown(wall)
        return web.json_response(result, headers={"Cache-Control": "no-store"})


def evidence_snapshot(engine):
    observation = engine.pbx_observation
    observation.drain()  # Reduce already-received facts before current ownership is checked.
    now = observation.clock()
    wall = observation.wall()
    owners = {}
    attended = getattr(engine, "_attended_transfer_agent_channel_to_call_id", {})
    predial = getattr(engine, "_predial_transfer_channel_to_call_id", {})
    if (
        type(attended) is dict
        and type(predial) is dict
        and len(attended) <= 500
        and len(predial) <= 500
    ):
        owners = {**attended, **predial}
        for key in attended.keys() & predial.keys():
            if attended[key] != predial[key]:
                owners.pop(key, None)
    known = observation.reducer.view(now=now)["coverage"]["state"] == "known"
    return {"now": now, "wall": wall, "owners": owners, "known": known}
