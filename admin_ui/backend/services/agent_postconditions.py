"""Declared post-conditions for registered chat actions, evaluated by Core (AG1 §3.6, contract §K).

After an action is dispatched, the agent may only read. Core compares the fresh read it
performed with the action's declared expectation and answers ``verified``,
``not_verified`` or ``inconclusive``; the model never decides. A read that carries no
specific evidence for the target is inconclusive, never verified.
"""
from dataclasses import dataclass, replace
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


def _service_ready(inputs, dispatch, read, result):
    target = inputs.get("service")
    for component in _items(result.get("components")):
        if isinstance(component, dict) and component.get("name") == target:
            return component.get("state") == "ready"
    return None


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


def _active_pipeline(inputs, dispatch, read, result):
    target = dispatch.get("target_pipeline")
    observed = result.get("active_pipeline", (result.get("settings") or {}).get("active_pipeline"))
    if not target or observed is None:
        return None
    return observed == target


def _agent_field(field, expected):
    def check(inputs, dispatch, read, result):
        agent = result.get("agent")
        if not result.get("found") or not isinstance(agent, dict) or agent.get("slug") != inputs.get("slug") or field not in agent:
            return None
        return agent[field] == expected(inputs)
    return check


def _revision_committed(inputs, dispatch, read, result):
    revision = dispatch.get("revision")
    if revision is None or result.get("rev", result.get("revision")) != revision:
        return None
    state = result.get("state")
    return state in {"committed", "applied"} if state is not None else None


def _call_seen(inputs, dispatch, read, result):
    call_id = dispatch.get("call_id")
    if not call_id:
        return None
    rows = _items(result.get("sessions")) + _items(result.get("calls"))
    ids = {r.get("call_id") or r.get("id") for r in rows if isinstance(r, dict)}
    return True if call_id in ids else None


POSTCONDITIONS = {
    "service.restart": Postcondition(("system_health",), 90, "The restarted service reports ready.", _service_ready),
    "pbx.reload_dialplan": Postcondition(("pbx_curated_read",), 120, "Asterisk reports a reload under 120 seconds ago.", _reload_age),
    "pbx.reload_pjsip": Postcondition(("pbx_curated_read",), 120, "Asterisk reports a reload under 120 seconds ago.", _reload_age),
    "pbx.qualify_endpoint": Postcondition(("pbx_extension_status",), 60, "The endpoint reports a qualified state.", _endpoint_qualified),
    "pbx.channel_hangup": Postcondition(("pbx_live_calls",), 60, "The channel is no longer live.", _channel_absent),
    "pbx.queue_member_pause": Postcondition(("pbx_extension_status",), 60, "The queue member shows the requested pause state.", _member_paused),
    "engine.switch": Postcondition(("effective_settings",), 60, "The active pipeline equals the target.", _active_pipeline),
    "engine.switch_back": Postcondition(("effective_settings",), 60, "The active pipeline equals the target.", _active_pipeline),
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


def evaluate(postcondition, inputs, dispatch, read, result):
    """Core's verdict for one fresh read; unrelated reads and missing evidence are inconclusive."""
    if postcondition is None or read not in postcondition.reads or not isinstance(result, dict):
        return INCONCLUSIVE
    try:
        verdict = postcondition.check(inputs or {}, dispatch or {}, read, result)
    except (TypeError, ValueError, AttributeError):
        return INCONCLUSIVE
    return INCONCLUSIVE if verdict is None else VERIFIED if verdict else NOT_VERIFIED
