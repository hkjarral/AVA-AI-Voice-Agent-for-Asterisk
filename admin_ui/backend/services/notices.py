"""Notification bell notices from existing Admin sources; read state lives in UI preferences."""
import asyncio
from datetime import datetime, timezone

from services import ui_preferences

KINDS = ("agents_attention", "providers_attention", "update", "whats_new", "bot_lifecycle")
_LIMIT = 20  # Per source, so read state stays well under the preferences cap.
_SOURCE_TIMEOUT = 2.0
# Short release notes keyed by the running major.minor version.
WHATS_NEW = {
    "8.0": {"title": "What's new in AVA 8.0",
            "detail": "Review your agents, check Asterisk readiness and link your own chat.",
            "href": "/setup?tab=whats-new"},
}


class NoticeConflict(ValueError):
    pass


def _iso(stamp):
    return datetime.fromtimestamp(stamp, timezone.utc).isoformat()


def _running_version():
    from src import __version__
    return __version__


async def _live_status():
    from api.live_status import get_live_status
    return await get_live_status()


def _cached_update_status():
    """The Updates page's last remote check; this never contacts the remote itself."""
    from api import system
    with system._updates_status_cache_lock():
        return system._UPDATES_STATUS_CACHE.get("data"), system._UPDATES_STATUS_CACHE.get("checked_at")


def _rollback_point():
    from api import system
    return system._rollback_point()


def _agents(principal):
    from services import dashboard
    result = dashboard.overview(principal, section="agents")
    agents = result["agents"]
    if agents.get("state") != "ready":
        return []
    rows = [row for row in agents["rows"] if row.get("enabled") and row.get("issues")][:_LIMIT]
    return [{"id": "agents_attention:" + row["slug"], "kind": "agents_attention", "title": row["name"] + " needs attention",
             "detail": row["issues"][0]["detail"], "href": f"/agents/{row['slug']}/edit", "severity": "warn",
             "created_at": result.get("observed_at")} for row in rows]


async def _providers():
    from api.support import sanitize_text
    from services.viewer_projection import routing_id
    snapshot = await _live_status()
    engine = (snapshot.get("components") or {}).get("ai_engine") or {}
    providers = (engine.get("details") or {}).get("providers") or {}
    stamp = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    items = []
    for key, info in sorted(providers.items()):
        name = routing_id(key, None)
        if name is None or not isinstance(info, dict) or info.get("ready") is not False:
            continue
        reason = sanitize_text(str(info.get("reason") or "not ready")[:160], mask_phones=True)
        items.append({"id": "providers_attention:" + name, "kind": "providers_attention", "title": name + " needs attention",
                      "detail": "Not ready for calls: " + reason, "href": "/providers/" + name, "severity": "warn",
                      "created_at": stamp})
    return items[:_LIMIT]


async def _update_notice(principal):
    if not principal.is_admin:
        return []
    data, checked_at = await asyncio.to_thread(_cached_update_status)
    tag = ((data or {}).get("remote") or {}).get("latest_tag")
    if not (isinstance(data, dict) and data.get("update_available") is True and isinstance(tag, str) and tag):
        return []
    detail = "Open Updates to review the changes and install."
    try:
        point = await asyncio.wait_for(asyncio.to_thread(_rollback_point), _SOURCE_TIMEOUT)
        if isinstance(point, dict) and point.get("available"):
            detail += " A rollback point from your last update is saved."
    except Exception:
        pass  # The rollback point is optional detail.
    return [{"id": "update:" + tag, "kind": "update", "title": f"AVA {tag} is available", "detail": detail,
             "href": "/updates", "severity": "info", "created_at": _iso(checked_at) if checked_at else None}]


def _whats_new():
    version = ".".join(str(_running_version()).split(".")[:2])
    note = WHATS_NEW.get(version)
    if note is None:
        return []
    return [{"id": "whats_new:" + version, "kind": "whats_new", **note, "severity": "info", "created_at": None}]


async def _bounded(source):
    try:
        return await asyncio.wait_for(source, _SOURCE_TIMEOUT)
    except Exception:
        return []  # A failed or slow source only drops its own notices.


async def _current(principal):
    from services import bot_removal
    groups = await asyncio.gather(_bounded(asyncio.to_thread(_agents, principal)), _bounded(_providers()),
                                  _bounded(_update_notice(principal)), _bounded(asyncio.to_thread(_whats_new)),
                                  _bounded(asyncio.to_thread(bot_removal.notices, principal)))
    return [item for group in groups for item in group]


def _state(prefs):
    state = prefs.get("notices")
    state = state if isinstance(state, dict) else {}
    return {key: [i for i in state.get(key) or [] if isinstance(i, str)] if isinstance(state.get(key), list) else []
            for key in ("read", "dismissed")}


def _payload(items, prefs):
    state = _state(prefs)
    shown = [{**item, "read": item["id"] in state["read"]} for item in items if item["id"] not in state["dismissed"]]
    return {"items": shown, "unread": sum(not item["read"] for item in shown)}


async def read(principal):
    items = await _current(principal)
    prefs = await asyncio.to_thread(ui_preferences.read, ui_preferences.owner(principal))
    return _payload(items, prefs)


async def mark(principal, notice_id, action):
    kind = notice_id.split(":", 1)[0]
    if kind not in KINDS:
        raise KeyError(notice_id)
    if action == "dismiss" and kind != "whats_new":
        raise NoticeConflict("Only What's new can be dismissed.")
    items = await _current(principal)
    current = {item["id"] for item in items}
    if notice_id not in current:
        raise KeyError(notice_id)

    def change(prefs):
        state = _state(prefs)
        # Read state for notices that are gone is dropped; a recurrence is new.
        state["read"] = [i for i in state["read"] if i in current and i != notice_id] + [notice_id]
        if action == "dismiss":
            state["dismissed"] = [i for i in state["dismissed"] if i != notice_id][-9:] + [notice_id]
        return {**prefs, "notices": state}

    prefs = await asyncio.to_thread(ui_preferences.mutate, ui_preferences.owner(principal), change)
    return _payload(items, prefs)
