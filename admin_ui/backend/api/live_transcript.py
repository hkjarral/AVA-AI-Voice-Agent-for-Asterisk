"""Selected-call live transcript: a bounded, content-granted proxy to the engine.

Nothing read here is logged, cached or published to the live-status hub.
"""
import asyncio
import re
import time
from collections import deque

from fastapi import APIRouter, Depends, Path, Query
from fastapi.responses import JSONResponse

from services.principal import Principal, get_principal
from services.route_policy import cap, policy
from services.topology import _route, _stamp
from src.core.models import canonical_agent_slug

router = APIRouter()

ENGINE_TIMEOUT_SECONDS = 2.0
WATCHERS_PER_REFERENCE = 8
WATCHER_IDLE_SECONDS = 5.0
REQUESTS_PER_SECOND = 4
MAX_TRACKED = 4096

STATES = {"waiting", "live", "ended"}
CAPABILITIES = {"finals", "finals_lagged", "finals_no_corrections", "none"}
ROLES = {"caller", "ava"}
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f​-‏‪-‮⁦-⁩]")
_RECORD_ID = re.compile(r"[A-Za-z0-9_.:-]{1,64}")

_watchers: dict[str, dict[str, float]] = {}
_requests: dict[str, deque] = {}


def _no_store(body, status=200, **headers):
    return JSONResponse(body, status_code=status, headers={"Cache-Control": "no-store", **headers})


def _admit(reference: str, principal: Principal, now: float) -> bool:
    """At most 4 requests/s per principal and 8 recent watchers per call."""
    key = f"{principal.kind}:{principal.id}"
    recent = _requests.setdefault(key, deque())
    while recent and now - recent[0] >= 1.0:
        recent.popleft()
    if len(recent) >= REQUESTS_PER_SECOND:
        return False
    watchers = _watchers.setdefault(reference, {})
    for other, seen in list(watchers.items()):
        if now - seen > WATCHER_IDLE_SECONDS:
            watchers.pop(other)
    if key not in watchers and len(watchers) >= WATCHERS_PER_REFERENCE:
        return False
    recent.append(now)
    watchers[key] = now
    for table in (_requests, _watchers):
        while len(table) > MAX_TRACKED:
            table.pop(next(iter(table)))
    return True


def _int(value):
    return value if type(value) is int and 0 <= value <= 2**53 else None


def _text(value):
    return _CONTROL.sub("", value)[:20000] if isinstance(value, str) else None


def _message(row):
    if not isinstance(row, dict):
        return None
    item = {name: _int(row.get(name)) for name in ("id", "seq", "rev")}
    text, at = _text(row.get("text")), _stamp(row.get("at"))
    if None in item.values() or row.get("role") not in ROLES or text is None or at is None:
        return None
    item.update(role=row["role"], text=text, at=at,
                **{flag: row.get(flag) is True for flag in ("final", "corrected", "interrupted")})
    return item


def project(data, reference):
    """Allowlist the engine body: known fields only, identifiers re-validated."""
    if not isinstance(data, dict) or data.get("reference") != reference or data.get("state") not in STATES:
        return None
    rows = data.get("messages") if isinstance(data.get("messages"), list) else []
    messages = [item for item in map(_message, rows[:1000]) if item is not None]
    record = data.get("history_record_id")
    return {
        "reference": reference, "state": data["state"],
        "agent_slug": canonical_agent_slug(data.get("agent_slug")),
        "effective_route": _route(data.get("effective_route")),
        "started_at": _stamp(data.get("started_at")), "observed_at": _stamp(data.get("observed_at")),
        "capability": data.get("capability") if data.get("capability") in CAPABILITIES else "none",
        "history_stored": data.get("history_stored") is True,
        "history_record_id": record if isinstance(record, str) and _RECORD_ID.fullmatch(record) else None,
        "cursor": _int(data.get("cursor")) or 0,
        "reset": data.get("reset") is True, "truncated": data.get("truncated") is True,
        "messages": messages,
    }


async def _fetch(reference: str, after: int):
    """Return (status, body) from the first engine URL that answers, else None."""
    import httpx
    from api import system

    def settings_for_read():
        return system._get_health_api_token(), system._ai_engine_health_urls("/sessions/transcript",
                                                                             discover_if_configured=True)

    token, urls = await asyncio.to_thread(settings_for_read)
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    params = {"reference": reference, "after": str(after)}
    try:
        async with asyncio.timeout(ENGINE_TIMEOUT_SECONDS):
            async with httpx.AsyncClient(timeout=ENGINE_TIMEOUT_SECONDS) as client:
                for url in urls:
                    try:
                        response = await client.get(url, params=params, headers=headers)
                        body = response.json()
                    except Exception:
                        continue
                    if response.status_code == 200 or (response.status_code == 404 and body == {"state": "expired"}):
                        return response.status_code, body
    except Exception:
        pass  # Timeout or transport failure: the caller answers 503.
    return None


@router.get("/calls/live/{reference}")
@policy(cap("calls.content"))
async def live_transcript(reference: str = Path(..., pattern="^[a-f0-9]{16}$"),
                          after: int = Query(0, ge=0, le=10**12),
                          principal: Principal = Depends(get_principal)):
    if not _admit(reference, principal, time.monotonic()):
        return _no_store({"state": "rate_limited"}, 429, **{"Retry-After": "1"})
    result = await _fetch(reference, after)
    if result is None:
        return _no_store({"state": "unavailable"}, 503)
    status, body = result
    if status == 404:
        return _no_store({"state": "expired"}, 404)
    projected = project(body, reference)
    if projected is None:
        return _no_store({"state": "unavailable"}, 503)
    return _no_store(projected)
