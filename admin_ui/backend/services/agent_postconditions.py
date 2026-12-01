"""Declared post-conditions for registered chat actions, evaluated by Core (AG1 §3.6, contract §K).

After an action is dispatched, the agent may only read. Core compares the fresh read it
performed with the action's declared expectation and answers ``verified``,
``not_verified`` or ``inconclusive``; the model never decides. A read that carries no
specific evidence for the target is inconclusive, never verified.
"""
from contextlib import closing
from dataclasses import dataclass, replace
import json
import re
from typing import Callable

VERIFIED, NOT_VERIFIED, INCONCLUSIVE = "verified", "not_verified", "inconclusive"


@dataclass(frozen=True)
class Postcondition:
    reads: tuple[str, ...]
    within_s: int
    summary: str
    check: Callable  # (inputs: dict, dispatch: dict, read: str, result: dict) -> True | False | None


def _items(value):
    return value if isinstance(value, list) else []


_READY = {"ready", "connected", "healthy"}
_NOT_READY = {"error", "disconnected", "down", "unreachable", "degraded"}


def _service_ready(inputs, dispatch, read, result):
    target = inputs.get("service")
    components = result.get("components")
    if isinstance(components, dict):
        # The catalog's system.health keys components by name with a status word.
        item = components.get(target)
        if isinstance(item, dict):
            state = str(item.get("status") or item.get("state") or "").lower()
            return True if state in _READY else False if state in _NOT_READY else None
    else:
        for component in _items(components):
            if isinstance(component, dict) and component.get("name") == target:
                return component.get("state") == "ready"
    if target == "admin_ui" and dispatch.get("state") == "done" and "verified" in str(dispatch.get("result") or "").lower():
        # Admin answers the read itself and never lists itself; Core's bound observation of the
        # fresh start is the evidence.
        return True
    return None


def catalog_read(name, arguments, result):
    """Map an agent tool call onto the read name and evidence a post-condition understands.
    A catalog read (`ava_read`) is named by its resource, `system.health` -> `system_health`,
    and its evidence is the envelope's `data`."""
    if name == "ava_read":
        resource = (arguments or {}).get("resource") if isinstance(arguments, dict) else None
        data = result.get("data") if isinstance(result, dict) else None
        return (resource.replace(".", "_") if isinstance(resource, str) else name,
                data if isinstance(data, dict) else result)
    return name, result


def _reload_age(inputs, dispatch, read, result):
    data = result.get("data")
    for key, value in (data.items() if isinstance(data, dict) else ()):
        if "reload" in str(key).lower() and isinstance(value, (int, float)) and not isinstance(value, bool):
            return value < 120
    return None


def _endpoint_qualified(inputs, dispatch, read, result):
    target = inputs.get("endpoint")
    for endpoint in _items(result.get("endpoints")):
        if isinstance(endpoint, dict) and target in (endpoint.get("name"), endpoint.get("endpoint"), endpoint.get("id")):
            state = str(endpoint.get("state") or endpoint.get("status") or "").lower()
            if state in {"reachable", "available", "ok", "registered", "online"}:
                return True
            if state in {"unreachable", "unavailable", "offline", "unregistered", "lagged"}:
                return False
    return None


def _channel_absent(inputs, dispatch, read, result):
    channels = result.get("live_channels")
    if not isinstance(channels, list):
        return None  # A count cannot prove which channel ended.
    names = {c.get("channel") or c.get("name") for c in channels if isinstance(c, dict)}
    return inputs.get("channel") not in names


def _member_paused(inputs, dispatch, read, result):
    for member in _items(result.get("members")):
        if isinstance(member, dict) and member.get("member") == inputs.get("member") and "paused" in member:
            return bool(member["paused"]) == bool(inputs.get("paused"))
    return None


def _routes_now(inputs, dispatch, read, result):
    """Engine switch: every bound agent's current route equals its bound destination.

    The agent's read of the agents is the trigger; Core decides from its own fresh read of
    the agent routes, because the model-facing projection does not show pipelines.
    """
    routes = (dispatch.get("inputs") or {}).get("routes")
    if dispatch.get("state") != "done" or not isinstance(routes, dict) or not routes:
        return None if dispatch.get("state") not in {"refused", "expired", "unknown"} else False
    from services import chat_engine_switch
    try:
        cfg = chat_engine_switch._config()
    except Exception:
        cfg = {}
    rows = chat_engine_switch._rows()
    if any(slug not in rows for slug in routes):
        return False
    return all(chat_engine_switch._route(rows[slug], cfg) == target for slug, target in routes.items())


def _agent_field(field, expected):
    def check(inputs, dispatch, read, result):
        agent = result.get("agent")
        if not result.get("found") or not isinstance(agent, dict) or agent.get("slug") != inputs.get("slug") or field not in agent:
            return None
        return agent[field] == expected(inputs)
    return check


def _revision_committed(inputs, dispatch, read, result):
    revision = dispatch.get("revision")
    if revision is None:
        return None
    if not result.get("found"):
        return False
    detail = result.get("revision") or {}
    if detail.get("rev") != revision:
        return None
    return detail.get("state") == "committed"


_CALL_FAILED = {"failed", "rejected", "error", "busy", "no_answer", "cancelled", "expired"}


def _call_seen(inputs, dispatch, read, result):
    call_id = dispatch.get("call_id")
    if not call_id:
        return False if dispatch.get("outcome") in _CALL_FAILED else None
    rows = _items(result.get("sessions")) + _items(result.get("calls"))
    if call_id in {r.get("call_id") or r.get("id") for r in rows if isinstance(r, dict)}:
        return True
    return False if dispatch.get("outcome") in _CALL_FAILED else None


POSTCONDITIONS = {
    "service.restart": Postcondition(("system_health",), 90, "The restarted service reports ready.", _service_ready),
    "pbx.reload_dialplan": Postcondition(("pbx_curated_read",), 120, "Asterisk reports a reload under 120 seconds ago.", _reload_age),
    "pbx.reload_pjsip": Postcondition(("pbx_curated_read",), 120, "Asterisk reports a reload under 120 seconds ago.", _reload_age),
    "pbx.qualify_endpoint": Postcondition(("pbx_extension_status",), 60, "The endpoint reports a qualified state.", _endpoint_qualified),
    "pbx.channel_hangup": Postcondition(("pbx_live_calls",), 60, "The channel is no longer live.", _channel_absent),
    "pbx.queue_member_pause": Postcondition(("pbx_extension_status",), 60, "The queue member shows the requested pause state.", _member_paused),
    "engine.switch": Postcondition(("get_agent", "list_agents"), 60, "Each switched agent routes to its target engine.",
                                   _routes_now),
    "engine.switch_back": Postcondition(("get_agent", "list_agents"), 60, "Each agent routes to its restored engine.",
                                        _routes_now),
    "agent.set_enabled": Postcondition(("get_agent",), 60, "The agent shows the requested enabled state.",
                                       _agent_field("is_active", lambda i: i.get("enabled"))),
    "agent.set_default": Postcondition(("get_agent",), 60, "The agent is the default.", _agent_field("is_default", lambda i: True)),
    "proposal.apply": Postcondition(("get_change",), 60, "The change shows the revision committed.", _revision_committed),
    "proposal.undo": Postcondition(("get_change",), 60, "The change shows the revision committed.", _revision_committed),
    "call.place": Postcondition(("list_active_calls", "list_calls"), 60, "The placed call appears in the call lists.", _call_seen),
}


def declare(actions):
    """Attach each registered action's post-condition; an undeclared action is a startup error."""
    missing = set(actions) - set(POSTCONDITIONS)
    if missing:
        raise RuntimeError(f"Registered actions need a postcondition: {sorted(missing)}")
    return {name: replace(action, postcondition=POSTCONDITIONS[name]) for name, action in actions.items()}


def dispatch_record(ref_id, name):
    """What Core knows about the dispatch: the intent's state, result and bound inputs, plus
    the committed revision (proposals and engine switches) or the placed call's id."""
    from services import agent_store
    record = {}
    with closing(agent_store.store()._connect()) as db:
        if name in {"proposal.apply", "proposal.undo"}:
            row = db.execute("SELECT max(revision) FROM chat_approval_results WHERE item=? AND action=?",
                             (ref_id, name.split(".")[1])).fetchone()
            return {"state": "done" if row and row[0] is not None else None, "revision": row[0] if row else None}
        row = db.execute("SELECT state,result,payload FROM chat_action_intents WHERE id=?", (ref_id,)).fetchone()
    if row is None:
        return record
    payload = json.loads(row["payload"] or "{}")
    if isinstance(payload, dict) and set(payload) == {"_review_inputs", "operator_quotes"}:
        payload = payload["_review_inputs"]
    record = {"state": row["state"], "result": row["result"], "inputs": payload}
    found = re.search(r"revision (\d+)", row["result"] or "")
    if found:
        record["revision"] = int(found.group(1))
    if name == "call.place" and isinstance(payload, dict) and payload.get("job_id"):
        from src.core import oneshot_jobs
        job = oneshot_jobs.get(payload["job_id"]) or {}
        record.update(call_id=job.get("attempt_id"), job_state=job.get("state"), outcome=job.get("outcome"))
    return record


def evaluate(postcondition, inputs, dispatch, read, result):
    """Core's verdict for one fresh read; unrelated reads and missing evidence are inconclusive."""
    if postcondition is None or read not in postcondition.reads or not isinstance(result, dict):
        return INCONCLUSIVE
    try:
        verdict = postcondition.check(inputs or {}, dispatch or {}, read, result)
    except (TypeError, ValueError, AttributeError):
        return INCONCLUSIVE
    return INCONCLUSIVE if verdict is None else VERIFIED if verdict else NOT_VERIFIED
